"""SMTP 邮件通知模块。"""

from __future__ import annotations

import os
import re
import smtplib
from dataclasses import dataclass
from email.mime.text import MIMEText
from typing import Literal


@dataclass(frozen=True)
class MailConfig:
	email_user: str
	email_pass: str
	email_to: list[str]
	email_sender: str
	smtp_server: str
	smtp_port: int

	@classmethod
	def from_env(cls) -> MailConfig:
		email_user = os.getenv('EMAIL_USER', '').strip()
		email_pass = os.getenv('EMAIL_PASS', '').strip()
		raw_to = os.getenv('EMAIL_TO', '').strip()
		email_to = [addr.strip() for addr in re.split(r'[,;\s]+', raw_to) if addr.strip()]

		if not email_user or not email_pass or not email_to:
			raise ValueError('邮件配置不完整，请设置 EMAIL_USER、EMAIL_PASS、EMAIL_TO')

		email_sender = os.getenv('EMAIL_SENDER', '').strip() or email_user
		custom_server = os.getenv('CUSTOM_SMTP_SERVER', '').strip()
		if custom_server:
			smtp_server = custom_server
		elif '@' in email_user:
			smtp_server = f'smtp.{email_user.split("@", 1)[1]}'
		else:
			raise ValueError('无法从 EMAIL_USER 推断 SMTP 服务器，请显式设置 CUSTOM_SMTP_SERVER')

		port_raw = os.getenv('CUSTOM_SMTP_PORT', '').strip()
		smtp_port = int(port_raw) if port_raw else 465

		return cls(
			email_user=email_user,
			email_pass=email_pass,
			email_to=email_to,
			email_sender=email_sender,
			smtp_server=smtp_server,
			smtp_port=smtp_port,
		)


def send_email(
	title: str,
	content: str,
	*,
	msg_type: Literal['text', 'html'] = 'text',
	config: MailConfig | None = None,
) -> None:
	"""发送邮件通知（默认 465 走 SSL，其他端口走 STARTTLS）。"""
	cfg = config or MailConfig.from_env()
	mime_subtype = 'plain' if msg_type == 'text' else 'html'

	msg = MIMEText(content, mime_subtype, 'utf-8')
	msg['From'] = f'Site Monitor <{cfg.email_sender}>'
	msg['To'] = ', '.join(cfg.email_to)
	msg['Subject'] = title

	if cfg.smtp_port == 465:
		with smtplib.SMTP_SSL(cfg.smtp_server, cfg.smtp_port, timeout=30) as server:
			server.login(cfg.email_user, cfg.email_pass)
			server.send_message(msg, to_addrs=cfg.email_to)
	else:
		with smtplib.SMTP(cfg.smtp_server, cfg.smtp_port, timeout=30) as server:
			server.ehlo()
			server.starttls()
			server.ehlo()
			server.login(cfg.email_user, cfg.email_pass)
			server.send_message(msg, to_addrs=cfg.email_to)
