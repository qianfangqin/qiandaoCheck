"""定时监控目标 URL 可访问性，支持通过 mihomo 轮换节点，在首次连通、断线和恢复时发送邮件。"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from utils.mailer import send_email
from utils.mihomo import DEFAULT_NODE_EXCLUDE, DEFAULT_PROXY_GROUP, MihomoController, compile_pattern
from utils.state import DEFAULT_STATE_FILE, NotifyMode, load_state, parse_notify_mode, save_state, should_notify

DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_ATTEMPTS = 5
BEIJING_TZ = timezone(timedelta(hours=8))
USER_AGENT = (
	'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
	'AppleWebKit/537.36 (KHTML, like Gecko) '
	'Chrome/131.0.0.0 Safari/537.36'
)


def _env_bool(name: str, default: bool = False) -> bool:
	raw = os.getenv(name)
	if raw is None or not raw.strip():
		return default
	return raw.strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
	raw = os.getenv(name, '').strip()
	if not raw:
		return default
	try:
		return max(minimum, int(raw))
	except ValueError:
		print(f'[WARN] Invalid {name}, using {default}')
		return default


def _env_float(name: str, default: float, *, minimum: float = 1.0) -> float:
	raw = os.getenv(name, '').strip()
	if not raw:
		return default
	try:
		return max(minimum, float(raw))
	except ValueError:
		print(f'[WARN] Invalid {name}, using {default}')
		return default


def parse_status_codes(raw: str | None) -> set[int] | None:
	if not raw or not raw.strip():
		return None
	codes: set[int] = set()
	for part in raw.split(','):
		item = part.strip()
		if not item:
			continue
		try:
			codes.add(int(item))
		except ValueError:
			print('[WARN] Ignore invalid status code in EXPECTED_STATUS_CODES')
	return codes or None


@dataclass(frozen=True)
class MonitorConfig:
	url: str
	timeout: float
	expected_status_codes: set[int] | None
	expected_keyword: str | None
	notify_mode: NotifyMode
	force_notify: bool
	notify_on_failure: bool
	state_file: Path
	proxy_url: str | None
	proxy_api_url: str | None
	proxy_api_secret: str | None
	proxy_group: str
	node_filter_raw: str | None
	node_exclude_raw: str
	max_attempts: int

	@classmethod
	def from_env(cls) -> MonitorConfig:
		url = os.getenv('MONITOR_URL', '').strip()
		if not url:
			raise ValueError('未配置监控目标地址，请设置环境变量 MONITOR_URL')

		exclude_raw = os.getenv('PROXY_NODE_EXCLUDE')
		if exclude_raw is None or not exclude_raw.strip():
			exclude_raw = DEFAULT_NODE_EXCLUDE

		return cls(
			url=url,
			timeout=_env_float('MONITOR_TIMEOUT_SECONDS', DEFAULT_TIMEOUT),
			expected_status_codes=parse_status_codes(os.getenv('EXPECTED_STATUS_CODES')),
			expected_keyword=os.getenv('EXPECTED_KEYWORD', '').strip() or None,
			notify_mode=parse_notify_mode(os.getenv('NOTIFY_MODE')),
			force_notify=_env_bool('FORCE_NOTIFY', False),
			notify_on_failure=_env_bool('NOTIFY_ON_FAILURE', False),
			state_file=Path(os.getenv('MONITOR_STATE_FILE', '').strip() or DEFAULT_STATE_FILE),
			proxy_url=os.getenv('MONITOR_PROXY_URL', '').strip() or None,
			proxy_api_url=os.getenv('MONITOR_PROXY_API_URL', '').strip() or None,
			proxy_api_secret=os.getenv('MONITOR_PROXY_API_SECRET', '').strip() or None,
			proxy_group=os.getenv('MONITOR_PROXY_GROUP', '').strip() or DEFAULT_PROXY_GROUP,
			node_filter_raw=os.getenv('PROXY_NODE_FILTER', '').strip() or None,
			node_exclude_raw=exclude_raw,
			max_attempts=_env_int('PROXY_MAX_ATTEMPTS', DEFAULT_MAX_ATTEMPTS),
		)


@dataclass(frozen=True)
class CheckResult:
	reachable: bool
	status_code: int | None = None
	elapsed_ms: int | None = None
	final_url: str | None = None
	node: str | None = None
	error: str | None = None


def check_once(
	url: str,
	*,
	proxy_url: str | None = None,
	timeout: float = DEFAULT_TIMEOUT,
	expected_status_codes: set[int] | None = None,
	expected_keyword: str | None = None,
	node_name: str | None = None,
	transport: httpx.BaseTransport | None = None,
) -> CheckResult:
	"""执行单次 HTTP 可访问性检测。"""
	start = time.monotonic()
	client_kwargs: dict[str, object] = {
		'timeout': timeout,
		'follow_redirects': True,
		'headers': {'User-Agent': USER_AGENT},
	}
	if transport is not None:
		client_kwargs['transport'] = transport
	elif proxy_url:
		client_kwargs['proxy'] = proxy_url

	try:
		with httpx.Client(**client_kwargs) as client:  # type: ignore[arg-type]
			resp = client.get(url)
	except Exception as exc:
		elapsed_ms = int((time.monotonic() - start) * 1000)
		return CheckResult(
			reachable=False,
			elapsed_ms=elapsed_ms,
			node=node_name,
			error=f'{type(exc).__name__}: {exc}',
		)

	elapsed_ms = int((time.monotonic() - start) * 1000)
	status_ok = (
		resp.status_code in expected_status_codes
		if expected_status_codes is not None
		else 200 <= resp.status_code < 400
	)
	if not status_ok:
		return CheckResult(
			reachable=False,
			status_code=resp.status_code,
			elapsed_ms=elapsed_ms,
			final_url=str(resp.url),
			node=node_name,
			error=f'HTTP {resp.status_code}',
		)

	if expected_keyword and expected_keyword not in resp.text:
		return CheckResult(
			reachable=False,
			status_code=resp.status_code,
			elapsed_ms=elapsed_ms,
			final_url=str(resp.url),
			node=node_name,
			error=f'响应中未找到关键词 "{expected_keyword}"',
		)

	return CheckResult(
		reachable=True,
		status_code=resp.status_code,
		elapsed_ms=elapsed_ms,
		final_url=str(resp.url),
		node=node_name,
	)


def run_check(config: MonitorConfig, *, preferred_node: str | None = None) -> CheckResult:
	"""按配置执行检测：优先通过 mihomo 订阅节点轮换访问，未配置控制 API 时使用静态代理或直连。"""
	if config.proxy_api_url and config.proxy_url:
		node_filter = compile_pattern(config.node_filter_raw, 'PROXY_NODE_FILTER')
		node_exclude = compile_pattern(config.node_exclude_raw, 'PROXY_NODE_EXCLUDE')

		try:
			with MihomoController(config.proxy_api_url, config.proxy_api_secret) as ctrl:
				candidates = ctrl.list_candidate_nodes(
					config.proxy_group,
					node_filter=node_filter,
					node_exclude=node_exclude,
					preferred_node=preferred_node,
				)
				if not candidates:
					print('[WARN] 未匹配到任何订阅节点，回退为当前默认代理出口检测')
					return check_once(
						config.url,
						proxy_url=config.proxy_url,
						timeout=config.timeout,
						expected_status_codes=config.expected_status_codes,
						expected_keyword=config.expected_keyword,
						node_name='AUTO',
					)

				last_result = CheckResult(reachable=False, error='未执行任何节点检测')
				for node in candidates[: config.max_attempts]:
					try:
						ctrl.select_node(config.proxy_group, node)
					except Exception as exc:
						last_result = CheckResult(reachable=False, node=node, error=f'切换节点失败: {exc}')
						continue

					result = check_once(
						config.url,
						proxy_url=config.proxy_url,
						timeout=config.timeout,
						expected_status_codes=config.expected_status_codes,
						expected_keyword=config.expected_keyword,
						node_name=node,
					)
					if result.reachable:
						return result

					last_result = result

				return last_result
		except Exception:
			print('[WARN] mihomo 控制 API 调用失败，回退为当前代理出口检测')
			return check_once(
				config.url,
				proxy_url=config.proxy_url,
				timeout=config.timeout,
				expected_status_codes=config.expected_status_codes,
				expected_keyword=config.expected_keyword,
				node_name='PROXY',
			)

	if config.proxy_url:
		return check_once(
			config.url,
			proxy_url=config.proxy_url,
			timeout=config.timeout,
			expected_status_codes=config.expected_status_codes,
			expected_keyword=config.expected_keyword,
			node_name='PROXY',
		)

	return check_once(
		config.url,
		proxy_url=None,
		timeout=config.timeout,
		expected_status_codes=config.expected_status_codes,
		expected_keyword=config.expected_keyword,
		node_name='DIRECT',
	)


def build_email_message(
	config: MonitorConfig, result: CheckResult, checked_at: str, *, recovered: bool = False
) -> tuple[str, str]:
	host = urlparse(config.url).netloc or config.url
	label = '站点已恢复' if recovered else '站点可访问'
	title = f'[{label}] {host} 已可正常访问 (HTTP {result.status_code})'
	lines = [
		'定时监控检测到目标站点已可访问：',
		'',
		f'目标地址: {config.url}',
		f'最终地址: {result.final_url or config.url}',
		f'状态码:   {result.status_code}',
		f'响应耗时: {result.elapsed_ms} ms',
		f'访问节点: {result.node or "DIRECT"}',
		f'检测时间: {checked_at}',
	]
	if config.expected_keyword:
		lines.append(f'关键词匹配: 已命中 "{config.expected_keyword}"')
	return title, '\n'.join(lines)


def build_failure_email_message(
	config: MonitorConfig, result: CheckResult, checked_at: str, *, test: bool = False
) -> tuple[str, str]:
	host = urlparse(config.url).netloc or config.url
	label = '测试/不可访问' if test else '站点不可访问'
	title = f'[{label}] {host} 当前无法访问'
	lines = [
		'本次为不可访问测试通知（邮件配置正常）。' if test else '定时监控检测到原本可访问的站点现已无法访问。',
		'',
		f'目标地址: {config.url}',
		f'状态码:   {result.status_code if result.status_code is not None else "无响应"}',
		f'失败原因: {result.error or "未知错误"}',
		f'尝试节点: {result.node or "DIRECT"}',
		f'检测时间: {checked_at}',
	]
	return title, '\n'.join(lines)


def main() -> int:
	load_dotenv()
	config = MonitorConfig.from_env()
	now_str = datetime.now(BEIJING_TZ).strftime('%Y-%m-%d %H:%M:%S (UTC+8)')

	print(f'[INFO] 开始检测 | 通知模式: {config.notify_mode} | 时间: {now_str}')

	state = load_state(config.state_file)
	result = run_check(config, preferred_node=state.last_node)
	notify = should_notify(
		state, reachable=result.reachable, mode=config.notify_mode, force_notify=config.force_notify
	)
	recovered = state.last_reachable is False and state.last_notified_at is not None

	state.last_checked_at = now_str
	state.last_reachable = result.reachable
	state.last_status_code = result.status_code
	state.last_error = result.error
	state.outage_notification_pending = False

	if result.reachable:
		state.last_node = result.node
		print(f'[INFO] 站点可访问 (HTTP {result.status_code}, {result.elapsed_ms}ms)')

		if notify:
			title, content = build_email_message(config, result, now_str, recovered=recovered)
			try:
				send_email(title, content)
				print('[SUCCESS] 邮件通知已发送')
				state.notified_for_current_up = True
				state.last_notified_at = now_str
			except Exception as exc:
				print(f'[ERROR] 邮件发送失败 ({type(exc).__name__})')
				save_state(state, config.state_file)
				return 1
		else:
			print(f'[INFO] 按通知策略 ({config.notify_mode}) 跳过重复发信')
	else:
		status = f'HTTP {result.status_code}' if result.status_code is not None else '无响应'
		print(f'[INFO] 站点当前不可访问 ({status})')
		# 重置当前周期的已通知标记，以便站点恢复时再次通知（on_recover 模式）
		state.notified_for_current_up = False
		if notify or config.notify_on_failure:
			title, content = build_failure_email_message(config, result, now_str, test=not notify)
			try:
				send_email(title, content)
				print('[SUCCESS] 断线通知已发送' if notify else '[SUCCESS] 不可访问测试邮件已发送')
			except Exception as exc:
				print(f'[ERROR] 邮件发送失败 ({type(exc).__name__})')
				# 下次检测仍不可访问时重试断线通知，测试邮件不重试。
				state.outage_notification_pending = notify
				save_state(state, config.state_file)
				return 1

	save_state(state, config.state_file)
	return 0


if __name__ == '__main__':
	try:
		sys.exit(main())
	except Exception as exc:
		if not os.getenv('GITHUB_ACTIONS'):
			raise
		# 异常详情可能包含请求地址、节点名或服务端返回的原文。
		print(f'[ERROR] 检测程序异常退出 ({type(exc).__name__})', file=sys.stderr)
		sys.exit(1)
