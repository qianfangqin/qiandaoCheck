"""mihomo / Clash 外部控制 API 封装与候选节点筛选。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from utils.state import node_fingerprint

DEFAULT_PROXY_GROUP = 'MONITOR'
# 机场常把流量、到期时间等信息伪装成节点，默认排除
DEFAULT_NODE_EXCLUDE = r'剩余|到期|过期|流量|官网|套餐|重置|订阅|expire|traffic|website'

_GROUP_TYPES = {'Selector', 'URLTest', 'Fallback', 'LoadBalance', 'Relay'}
_BUILTIN_TYPES = {'Direct', 'Reject', 'RejectDrop', 'Pass', 'Compatible'}
_BUILTIN_NAMES = {'DIRECT', 'REJECT', 'REJECT-DROP', 'PASS', 'PASS-RULE', 'COMPATIBLE', 'GLOBAL', 'AUTO'}


def compile_pattern(raw: str | None, name: str = 'pattern') -> re.Pattern[str] | None:
	"""编译正则表达式（忽略大小写），非法正则打印警告并返回 None。"""
	if raw is None or not raw.strip():
		return None
	try:
		return re.compile(raw.strip(), re.IGNORECASE)
	except re.error:
		print(f'[WARN] Invalid regex in {name}, ignoring')
		return None


def _last_delay(info: dict[str, Any] | None) -> int | None:
	"""从 mihomo 节点信息中提取最近一次正数测速延迟（ms）。"""
	if not isinstance(info, dict):
		return None
	history = info.get('history')
	if not isinstance(history, list) or not history:
		return None
	for item in reversed(history):
		if isinstance(item, dict):
			delay = item.get('delay')
			if isinstance(delay, (int, float)) and delay > 0:
				return int(delay)
	return None


class MihomoController:
	"""mihomo 外部控制 API 的轻量客户端。"""

	def __init__(
		self,
		api_url: str,
		secret: str | None = None,
		*,
		timeout: float = 10.0,
		transport: httpx.BaseTransport | None = None,
	) -> None:
		headers = {'Authorization': f'Bearer {secret}'} if secret else {}
		kwargs: dict[str, Any] = {
			'base_url': api_url.rstrip('/'),
			'headers': headers,
			'timeout': timeout,
		}
		if transport is not None:
			kwargs['transport'] = transport
		self._client = httpx.Client(**kwargs)

	def close(self) -> None:
		self._client.close()

	def __enter__(self) -> MihomoController:
		return self

	def __exit__(self, *args: object) -> None:
		self.close()

	def provider_proxies(self) -> dict[str, dict[str, Any]]:
		"""拉取 proxy-providers 中的订阅节点。"""
		try:
			resp = self._client.get('/providers/proxies')
			resp.raise_for_status()
			data = resp.json()
		except Exception:
			print('[WARN] Failed to list proxy providers')
			return {}

		providers = data.get('providers') if isinstance(data, dict) else None
		if not isinstance(providers, dict):
			return {}

		nodes: dict[str, dict[str, Any]] = {}
		for provider in providers.values():
			if not isinstance(provider, dict):
				continue
			for item in provider.get('proxies') or []:
				if isinstance(item, dict) and item.get('name'):
					nodes[str(item['name'])] = item
		return nodes

	def proxies(self) -> dict[str, dict[str, Any]]:
		"""合并 /proxies 与 /providers/proxies 返回完整节点字典。"""
		resp = self._client.get('/proxies')
		resp.raise_for_status()
		data = resp.json()
		raw_proxies = data.get('proxies') if isinstance(data, dict) else None
		merged: dict[str, dict[str, Any]] = dict(raw_proxies) if isinstance(raw_proxies, dict) else {}
		for name, info in self.provider_proxies().items():
			merged.setdefault(name, info)
		return merged

	def group_members(self, group: str, all_proxies: dict[str, dict[str, Any]] | None = None) -> list[str]:
		"""返回指定 Selector 策略组的全部成员名称。"""
		all_proxies = all_proxies if all_proxies is not None else self.proxies()
		info = all_proxies.get(group)
		if not info:
			raise RuntimeError(f'Proxy group "{group}" not found in mihomo')
		if info.get('type') != 'Selector':
			raise RuntimeError(f'Proxy group "{group}" is not a Selector (got {info.get("type")})')
		members = info.get('all') or []
		return [str(m) for m in members]

	def select_node(self, group: str, node: str) -> None:
		"""切换指定策略组当前使用的节点。"""
		encoded_group = quote(group, safe='')
		resp = self._client.put(f'/proxies/{encoded_group}', json={'name': node})
		resp.raise_for_status()

	def list_candidate_nodes(
		self,
		group: str = DEFAULT_PROXY_GROUP,
		*,
		node_filter: re.Pattern[str] | None = None,
		node_exclude: re.Pattern[str] | None = None,
		preferred_node: str | None = None,
	) -> list[str]:
		"""列出经过滤并按测速延迟排序的真实候选节点。"""
		all_proxies = self.proxies()
		members = self.group_members(group, all_proxies)

		candidates: list[tuple[int, int, str]] = []
		for idx, name in enumerate(members):
			if name.upper() in _BUILTIN_NAMES:
				continue
			info = all_proxies.get(name)
			if isinstance(info, dict):
				node_type = str(info.get('type', ''))
				if node_type in _GROUP_TYPES or node_type in _BUILTIN_TYPES:
					continue
			if node_exclude and node_exclude.search(name):
				continue
			if node_filter and not node_filter.search(name):
				continue

			delay = _last_delay(info)
			# 有正数延迟的排在前面并按延迟升序，未测速的排在后面保持原顺序
			sort_key = delay if delay is not None else 999_999
			candidates.append((sort_key, idx, name))

		candidates.sort(key=lambda item: (item[0], item[1]))
		ordered = [name for _, _, name in candidates]

		if preferred_node and preferred_node not in ordered and preferred_node.startswith('sha256:'):
			preferred_node = next((name for name in ordered if node_fingerprint(name) == preferred_node), None)
		if preferred_node and preferred_node in ordered:
			ordered.remove(preferred_node)
			ordered.insert(0, preferred_node)

		return ordered
