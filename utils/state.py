"""监控状态持久化与防重复通知策略。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

NotifyMode = Literal['on_recover', 'once', 'always']
DEFAULT_STATE_FILE = Path('monitor_state.json')


@dataclass
class MonitorState:
	last_reachable: bool | None = None
	notified_for_current_up: bool = False
	last_notified_at: str | None = None
	last_checked_at: str | None = None
	last_status_code: int | None = None
	last_node: str | None = None
	last_error: str | None = None
	outage_notification_pending: bool = False


def load_state(path: Path = DEFAULT_STATE_FILE) -> MonitorState:
	if not path.exists():
		return MonitorState()
	try:
		data = json.loads(path.read_text(encoding='utf-8'))
		if not isinstance(data, dict):
			return MonitorState()
		return MonitorState(
			last_reachable=data.get('last_reachable'),
			notified_for_current_up=bool(data.get('notified_for_current_up', False)),
			last_notified_at=data.get('last_notified_at'),
			last_checked_at=data.get('last_checked_at'),
			last_status_code=data.get('last_status_code'),
			last_node=data.get('last_node'),
			last_error=data.get('last_error'),
			outage_notification_pending=bool(data.get('outage_notification_pending', False)),
		)
	except Exception:
		print('[WARN] Failed to load state file, starting fresh')
		return MonitorState()


def node_fingerprint(name: str) -> str:
	return 'sha256:' + hashlib.sha256(name.encode('utf-8')).hexdigest()


def save_state(state: MonitorState, path: Path = DEFAULT_STATE_FILE) -> None:
	data = asdict(state)
	if os.getenv('GITHUB_ACTIONS'):
		# Actions 缓存只需匹配上次成功的节点，错误原文可能包含目标网址。
		data['last_error'] = None
		if state.last_node and not re.fullmatch(r'sha256:[0-9a-f]{64}', state.last_node):
			data['last_node'] = node_fingerprint(state.last_node)
	path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def parse_notify_mode(raw: str | None) -> NotifyMode:
	value = (raw or '').strip().lower()
	if value in ('', 'on_recover'):
		return 'on_recover'
	if value == 'once':
		return 'once'
	if value == 'always':
		return 'always'
	print('[WARN] Unknown NOTIFY_MODE, falling back to on_recover')
	return 'on_recover'


def should_notify(
	state: MonitorState,
	*,
	reachable: bool,
	mode: NotifyMode,
	force_notify: bool = False,
) -> bool:
	"""根据上次保存的状态判断本次检测是否需要发送通知。"""
	if not reachable:
		return mode == 'on_recover' and (state.last_reachable is True or state.outage_notification_pending)
	if force_notify:
		return True
	if mode == 'always':
		return True
	if mode == 'once':
		return state.last_notified_at is None
	# 默认 on_recover：当前可访问周期内尚未通知过则发一次
	return not state.notified_for_current_up
