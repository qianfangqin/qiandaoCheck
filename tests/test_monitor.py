"""单元测试：覆盖访问判定、mihomo 节点筛选、防重复通知策略和邮件发送。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from monitor import CheckResult, MonitorConfig, check_once, main, run_check
from utils.mailer import MailConfig, send_email
from utils.mihomo import DEFAULT_NODE_EXCLUDE, MihomoController, compile_pattern
from utils.state import MonitorState, load_state, save_state, should_notify


def test_check_once_success_and_keyword():
	def handler(request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, text='<html>Hello New-API</html>')

	transport = httpx.MockTransport(handler)
	ok = check_once('https://example.com', expected_keyword='New-API', transport=transport)
	assert ok.reachable is True
	assert ok.status_code == 200

	miss = check_once('https://example.com', expected_keyword='不存在的词', transport=transport)
	assert miss.reachable is False
	assert '关键词' in (miss.error or '')


def test_check_once_http_502():
	def handler(request: httpx.Request) -> httpx.Response:
		return httpx.Response(502, text='Bad Gateway')

	result = check_once('https://example.com', transport=httpx.MockTransport(handler))
	assert result.reachable is False
	assert result.status_code == 502


def test_missing_monitor_url_raises(monkeypatch):
	monkeypatch.delenv('MONITOR_URL', raising=False)
	with pytest.raises(ValueError, match='MONITOR_URL'):
		MonitorConfig.from_env()


@pytest.mark.parametrize('github_actions', ['', 'true'])
def test_mihomo_candidate_node_filtering_and_ordering(github_actions, tmp_path: Path, monkeypatch):
	def handler(request: httpx.Request) -> httpx.Response:
		if request.url.path == '/proxies':
			return httpx.Response(
				200,
				json={
					'proxies': {
						'MONITOR': {
							'type': 'Selector',
							'all': ['AUTO', '剩余流量: 100GB', '日本 01', '香港 01', '美国 01', '香港 02'],
						},
						'AUTO': {'type': 'URLTest', 'all': ['日本 01', '香港 01']},
					}
				},
			)
		if request.url.path == '/providers/proxies':
			return httpx.Response(
				200,
				json={
					'providers': {
						'subscription1': {
							'proxies': [
								{'name': '剩余流量: 100GB', 'type': 'Shadowsocks', 'history': []},
								{'name': '日本 01', 'type': 'Vmess', 'history': [{'delay': 120}]},
								{'name': '香港 01', 'type': 'Vmess', 'history': [{'delay': 80}]},
								{'name': '美国 01', 'type': 'Vmess', 'history': []},
								{'name': '香港 02', 'type': 'Vmess', 'history': [{'delay': 200}]},
							]
						}
					}
				},
			)
		return httpx.Response(404)

	monkeypatch.setenv('GITHUB_ACTIONS', github_actions)
	state_file = tmp_path / 'state.json'
	save_state(MonitorState(last_node='香港 02'), state_file)
	state = load_state(state_file)
	if github_actions:
		assert '香港 02' not in state_file.read_text(encoding='utf-8')
	else:
		assert state.last_node == '香港 02'
	with MihomoController('http://127.0.0.1:9090', transport=httpx.MockTransport(handler)) as ctrl:
		nodes = ctrl.list_candidate_nodes(
			'MONITOR',
			node_filter=compile_pattern('香港|日本'),
			node_exclude=compile_pattern(DEFAULT_NODE_EXCLUDE),
			preferred_node=state.last_node,
		)
	# 首选节点排最前，其余按延迟升序，且排除了 AUTO / 流量信息 / 美国
	assert nodes == ['香港 02', '香港 01', '日本 01']


def test_state_and_notify_modes(tmp_path: Path):
	state_file = tmp_path / 'monitor_state.json'
	state = MonitorState()

	# 首次可访问：on_recover 应通知
	assert should_notify(state, reachable=False, mode='on_recover') is False
	assert should_notify(state, reachable=True, mode='on_recover') is True
	state.last_reachable = True
	state.notified_for_current_up = True
	state.last_notified_at = '2026-12-14 16:00:00 (UTC+8)'
	save_state(state, state_file)

	loaded = load_state(state_file)
	assert loaded.notified_for_current_up is True
	assert should_notify(loaded, reachable=True, mode='on_recover') is False
	assert should_notify(loaded, reachable=True, mode='always') is True
	assert should_notify(loaded, reachable=True, mode='once') is False
	assert should_notify(loaded, reachable=True, mode='on_recover', force_notify=True) is True
	assert should_notify(loaded, reachable=False, mode='on_recover') is True
	assert should_notify(loaded, reachable=False, mode='once') is False
	assert should_notify(loaded, reachable=False, mode='always') is False

	# 掉线后恢复：on_recover 会再次通知，once 不会
	loaded.last_reachable = False
	loaded.notified_for_current_up = False
	assert should_notify(loaded, reachable=False, mode='on_recover') is False
	assert should_notify(loaded, reachable=True, mode='on_recover') is True
	assert should_notify(loaded, reachable=True, mode='once') is False


def test_workflow_migrates_old_cache_without_hashing_twice(tmp_path: Path, monkeypatch):
	state_file = tmp_path / 'state.json'
	monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
	save_state(MonitorState(last_node='sha256:private-node', last_reachable=True), state_file)
	monkeypatch.setenv('GITHUB_ACTIONS', 'true')
	save_state(load_state(state_file), state_file)
	migrated = load_state(state_file)
	assert 'private-node' not in state_file.read_text(encoding='utf-8')
	assert migrated.last_reachable is True
	save_state(migrated, state_file)
	assert load_state(state_file).last_node == migrated.last_node


def test_default_notifications_across_checks(tmp_path: Path):
	env = {'MONITOR_URL': 'https://example.com', 'MONITOR_STATE_FILE': str(tmp_path / 'state.json')}
	up = CheckResult(reachable=True, status_code=200)
	down = CheckResult(reachable=False, status_code=502, error='HTTP 502')
	with (
		patch.dict('os.environ', env, clear=True),
		patch('monitor.load_dotenv'),
		patch('monitor.run_check', side_effect=[down, down, up, up, down, down, up, up, down]),
		patch('monitor.send_email') as mock_send,
	):
		for expected_count in [0, 0, 1, 1, 2, 2, 3, 3, 4]:
			assert main() == 0
			assert mock_send.call_count == expected_count

	first, outage, recovery, second_outage = mock_send.call_args_list
	assert '可访问' in first.args[0]
	assert '站点不可访问' in outage.args[0]
	assert '测试' not in outage.args[1]
	assert 'HTTP 502' in outage.args[1]
	assert '恢复' in recovery.args[0]
	assert '站点不可访问' in second_outage.args[0]


def test_failed_outage_email_retries_while_down(tmp_path: Path):
	state_file = tmp_path / 'state.json'
	save_state(MonitorState(last_reachable=True, notified_for_current_up=True), state_file)
	env = {'MONITOR_URL': 'https://example.com', 'MONITOR_STATE_FILE': str(state_file)}
	with (
		patch.dict('os.environ', env, clear=True),
		patch('monitor.load_dotenv'),
		patch('monitor.run_check', return_value=CheckResult(reachable=False, error='timeout')),
		patch('monitor.send_email', side_effect=[OSError('SMTP unavailable'), None]) as mock_send,
	):
		assert main() == 1
		assert load_state(state_file).last_reachable is False
		assert main() == 0
		assert main() == 0
		assert mock_send.call_count == 2


def test_workflow_logs_hide_site_and_nodes_but_email_keeps_details(tmp_path: Path, capsys):
	env = {
		'GITHUB_ACTIONS': 'true',
		'MONITOR_URL': 'https://private.example/path',
		'MONITOR_STATE_FILE': str(tmp_path / 'state.json'),
		'MONITOR_PROXY_URL': 'http://proxy.example:7890',
		'MONITOR_PROXY_API_URL': 'http://control.example:9090',
	}
	detail = 'private.example via private-node'
	up = CheckResult(reachable=True, status_code=200, elapsed_ms=20, node='private-node')
	down = CheckResult(reachable=False, status_code=502, node='private-node', error=detail)
	with (
		patch.dict('os.environ', env, clear=True),
		patch('monitor.load_dotenv'),
		patch('monitor.MihomoController') as controller,
		patch('monitor.check_once', side_effect=[up, down]),
		patch('monitor.send_email', side_effect=[None, OSError(detail)]) as send,
	):
		ctrl = controller.return_value.__enter__.return_value
		ctrl.list_candidate_nodes.return_value = ['failed-node', 'private-node']
		ctrl.select_node.side_effect = [RuntimeError(detail), None, RuntimeError(detail), None]
		assert main() == 0
		assert main() == 1

	captured = capsys.readouterr()
	log = captured.out + captured.err
	cache = Path(env['MONITOR_STATE_FILE']).read_text(encoding='utf-8')
	assert 'HTTP 200' in log and 'HTTP 502' in log
	assert '邮件发送失败' in log
	for private_value in ('private.example', 'proxy.example', 'control.example', 'private-node', 'failed-node'):
		assert private_value not in log
		assert private_value not in cache
	for call in send.call_args_list:
		assert env['MONITOR_URL'] in call.args[1]
		assert 'private-node' in call.args[1]


@pytest.mark.parametrize('proxy', ['', 'http://proxy.example:7890'])
def test_direct_and_static_proxy_logs_hide_urls(proxy: str, capsys):
	env = {'MONITOR_URL': 'https://private.example/path', 'MONITOR_PROXY_URL': proxy}
	with patch.dict('os.environ', env, clear=True), patch('monitor.check_once'):
		run_check(MonitorConfig.from_env())
	captured = capsys.readouterr()
	assert '.example' not in captured.out + captured.err


def test_send_email_ssl():
	cfg = MailConfig(
		email_user='sender@qq.com',
		email_pass='auth-code',
		email_to=['a@example.com', 'b@example.com'],
		email_sender='sender@qq.com',
		smtp_server='smtp.qq.com',
		smtp_port=465,
	)
	mock_server = MagicMock()
	with patch('smtplib.SMTP_SSL') as mock_ssl:
		mock_ssl.return_value.__enter__.return_value = mock_server
		send_email('测试标题', '测试正文', config=cfg)

	mock_ssl.assert_called_once_with('smtp.qq.com', 465, timeout=30)
	mock_server.login.assert_called_once_with('sender@qq.com', 'auth-code')
	mock_server.send_message.assert_called_once()


def test_notify_on_failure_sends_test_email_without_marking_up(tmp_path: Path, monkeypatch):
	state_file = tmp_path / 'monitor_state.json'
	monkeypatch.setenv('MONITOR_URL', 'https://example.com')
	monkeypatch.setenv('MONITOR_STATE_FILE', str(state_file))
	monkeypatch.setenv('NOTIFY_ON_FAILURE', 'true')
	monkeypatch.delenv('MONITOR_PROXY_URL', raising=False)
	monkeypatch.delenv('MONITOR_PROXY_API_URL', raising=False)

	fake_result = CheckResult(reachable=False, status_code=502, node='香港 01', error='HTTP 502')
	with (
		patch('monitor.run_check', return_value=fake_result),
		patch('monitor.send_email') as mock_send,
	):
		exit_code = main()

	assert exit_code == 0
	mock_send.assert_called_once()
	title, body = mock_send.call_args.args
	assert '测试/不可访问' in title
	assert 'HTTP 502' in body
	assert '香港 01' in body

	# 发送失败测试邮件不应标记当前周期已通知，避免影响后续恢复通知
	loaded = load_state(state_file)
	assert loaded.last_reachable is False
	assert loaded.notified_for_current_up is False
	assert loaded.last_notified_at is None

