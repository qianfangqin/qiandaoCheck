"""监控状态持久化与防重复通知策略。"""

from __future__ import annotations

import json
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
		)
	except Exception as exc:
		print(f'[WARN] Failed to load state file {path}: {exc}, starting fresh')
		return MonitorState()


def save_state(state: MonitorState, path: Path = DEFAULT_STATE_FILE) -> None:
	path.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def parse_notify_mode(raw: str | None) -> NotifyMode:
	value = (raw or '').strip().lower()
	if value in ('', 'on_recover'):
		return 'on_recover'
	if value == 'once':
		return 'once'
	if value == 'always':
		return 'always'
	print(f'[WARN] Unknown NOTIFY_MODE "{raw}", falling back to on_recover')
	return 'on_recover'


def should_notify(
	state: MonitorState,
	*,
	reachable: bool,
	mode: NotifyMode,
	force_notify: bool = False,
) -> bool:
	"""判断本次检测结果是否需要发送邮件通知。"""
	if not reachable:
		return False
	if force_notify:
		return True
	if mode == 'always':
		return True
	if mode == 'once':
		return state.last_notified_at is None
	# 默认 on_recover：当前可访问周期内尚未通知过则发一次
	return not state.notified_for_current_up
