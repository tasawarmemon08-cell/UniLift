"""UniLift HTML email notifications with plain-text fallback.

Configure SMTP_USER and SMTP_PASS (Gmail App Password for Gmail).
SMTP_PORT=465 uses implicit TLS; other ports use STARTTLS (587 by default).
"""
import logging
import os
import re
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr
from html import escape

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='unilift-email')
_log = logging.getLogger('unilift.email')
_LOCAL_PART_RE = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*\Z")
_DOMAIN_LABEL_RE = re.compile(r'(?!-)[A-Za-z0-9-]{1,63}(?<!-)\Z')
# Show email status in the server terminal (uvicorn does not configure this logger).
if not _log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter('%(levelname)s [email] %(message)s'))
    _log.addHandler(_handler)
    _log.setLevel(logging.INFO)


def _load_dotenv():
    """Load simple KEY=VALUE settings from the project .env without overriding OS variables."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    try:
        with open(env_path, 'r', encoding='utf-8-sig') as file:
            for raw_line in file:
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()
                if value.startswith(('\"', "'")) and value.endswith(value[0]):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
    except FileNotFoundError:
        pass
    except OSError:
        _log.exception('Could not read the project .env file.')


_load_dotenv()


def is_valid_email_address(address):
    """Check email address syntax and domain-label structure without external lookups."""
    if not isinstance(address, str):
        return False
    address = address.strip()
    if len(address) > 254 or address.count('@') != 1:
        return False
    local, domain = address.rsplit('@', 1)
    if len(local) > 64 or not _LOCAL_PART_RE.fullmatch(local):
        return False
    try:
        domain = domain.encode('idna').decode('ascii')
    except UnicodeError:
        return False
    labels = domain.split('.')
    if len(labels) < 2 or not all(_DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return False
    return bool(re.fullmatch(r'(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{2,59})', labels[-1]))


def tel_link(phone):
    """Return an international tel: URI for Pakistani/local phone formats."""
    raw = (phone or '').strip()
    digits = re.sub(r'\D', '', raw)
    if digits.startswith('0092'):
        digits = digits[2:]
    elif digits.startswith('0'):
        digits = '92' + digits[1:]
    elif len(digits) == 10 and digits.startswith('3'):
        digits = '92' + digits
    return f'tel:+{digits}' if digits else ''


def plain_text(subject, body, details, phone, actions=(), owner_sender=False):
    lines = [subject, '=' * len(subject), '']
    if owner_sender:
        lines.extend(['OWNER', 'Tasawar Memon', ''])
    lines.extend([body, ''])
    lines.extend(f'• {label}: {value}' for label, value in details)
    if phone:
        lines.append(f'• Contact number: {phone} ({tel_link(phone)})')
    for label, url in actions:
        lines.append(f'• {label}: {url}')
    lines.extend(['', 'Open UniLift to view the details.', 'This is an automatic notification from UniLift.'])
    return '\n'.join(lines)


def html_page(subject, body, details, phone, actions=(), owner_sender=False):
    items = ''.join(
        '<li style="margin:0 0 10px;padding-left:3px;line-height:1.55">'
        f'<strong style="color:#17231c">{escape(str(label))}:</strong> '
        f'<span>{escape(str(value))}</span></li>'
        for label, value in details
    )
    call = ''
    if phone:
        link = escape(tel_link(phone), quote=True)
        safe_phone = escape(str(phone))
        items += (
            '<li style="margin:0 0 6px;padding-left:3px;line-height:1.55">'
            '<strong style="color:#17231c">Contact number:</strong> '
            f'<a href="{link}" style="color:#276b22;font-weight:700;text-decoration:underline">{safe_phone}</a></li>'
        )
        call = (
            '<div style="text-align:center;margin:24px 0 4px">'
            f'<a href="{link}" style="display:inline-block;background:#a8ed63;color:#07110d;'
            'padding:13px 28px;border-radius:8px;text-decoration:none;font-weight:700">'
            '&#128222;&nbsp; Call now</a></div>'
        )
    box = ''
    if items:
        box = (
            '<div style="margin:22px 0 8px;padding:18px 20px;background:#f3faed;'
            'border:1px solid #e1efd6;border-left:4px solid #a8ed63;border-radius:9px">'
            '<h3 style="margin:0 0 14px;font-size:15px;color:#263b2a">Ride details</h3>'
            f'<ul style="padding-left:20px;margin:0">{items}</ul></div>'
        )
    action_html = ''
    if actions:
        buttons = []
        for label, url in actions:
            is_decline = 'decline' in label.lower() or 'disapprove' in label.lower()
            background = '#fff1f1' if is_decline else '#a8ed63'
            color = '#9f1d20' if is_decline else '#07110d'
            border = '#f3b6b6' if is_decline else '#a8ed63'
            buttons.append(
                f'<a href="{escape(str(url), quote=True)}" style="display:inline-block;margin:6px;'
                f'padding:13px 24px;border-radius:8px;border:1px solid {border};'
                f'background:{background};color:{color};text-decoration:none;font-weight:800">'
                f'{escape(str(label))}</a>'
            )
        action_html = (
            '<div style="text-align:center;margin:24px 0 6px">'
            + ''.join(buttons) +
            '</div>'
        )
    owner_block = ''
    header_badge = ''
    body_html = f'<p style="margin:0;line-height:1.7;color:#435047">{escape(str(body)).replace(chr(10), "<br>")}</p>'
    footer_note = (
        "You're receiving this email because email notifications are enabled on your UniLift account.<br>"
        "This is an automatic message — please do not reply directly."
    )
    if owner_sender:
        header_badge = (
            '<span style="float:right;font-size:10px;font-weight:800;letter-spacing:1.3px;'
            'text-transform:uppercase;background:#132a1e;color:#a8ed63;border:1px solid #2b543a;'
            'padding:5px 10px;border-radius:999px;margin-top:2px">OWNER MESSAGE</span>'
        )
        owner_block = (
            '<div style="margin:0 0 18px;padding:12px 16px;background:#f3faed;'
            'border:1px solid #dcecd0;border-left:4px solid #a8ed63;border-radius:10px">'
            '<div style="font-size:10px;font-weight:800;letter-spacing:1.6px;text-transform:uppercase;color:#4d7a47;line-height:1.2">OWNER</div>'
            '<div style="font-size:18px;font-weight:800;color:#0f1d14;margin-top:3px;letter-spacing:-.2px">Tasawar Memon</div>'
            '</div>'
        )
        body_html = (
            '<div style="margin:6px 0 4px;padding:16px 18px;background:#f9fbf8;'
            'border:1px solid #e6ece4;border-radius:10px;line-height:1.75;color:#27352b;font-size:15px">'
            f'{escape(str(body)).replace(chr(10), "<br>")}'
            '</div>'
        )
        footer_note = (
            'Official message from <strong>Tasawar Memon</strong> (Owner, UniLift).<br>'
            'Sent via UniLift Owner Portal.'
        )
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0;padding:28px 12px;background:#eef2ef;font-family:Arial,Helvetica,sans-serif;color:#17231c">
<div style="max-width:580px;margin:0 auto;background:#fff;border:1px solid #e3e9e3;border-radius:14px;overflow:hidden">
  <div style="background:#07110d;padding:22px 28px;color:#a8ed63;font-size:23px;font-weight:800;letter-spacing:.3px">UniLift{header_badge}</div>
  <div style="padding:28px">
    <div style="font-size:11px;font-weight:700;letter-spacing:1.4px;text-transform:uppercase;color:#63805e;margin-bottom:9px">{'Owner Announcement' if owner_sender else 'Notification'}</div>
    {owner_block}
    <h2 style="margin:0 0 14px;font-size:22px;line-height:1.3;color:#17231c">{escape(str(subject))}</h2>
    {body_html}
    {box}{call}{action_html}
  </div>
  <div style="background:#f7f9f6;border-top:1px solid #edf0ec;padding:17px 28px;color:#738078;font-size:12px;line-height:1.6">
    {footer_note}
  </div>
</div></body></html>'''


def _deliver(to, subject, body, details, phone, user, password, actions=(), owner_sender=False):
    msg = EmailMessage()
    msg['From'] = formataddr(('UniLift', user))
    msg['To'] = to
    msg['Subject'] = subject if subject.lower().startswith('unilift') else f'UniLift: {subject}'
    msg['X-Mailer'] = 'UniLift notification service'
    msg.set_content(plain_text(subject, body, details, phone, actions, owner_sender=owner_sender))
    msg.add_alternative(html_page(subject, body, details, phone, actions, owner_sender=owner_sender), subtype='html')

    host = os.environ.get('SMTP_HOST', 'smtp.gmail.com').strip()
    try:
        port = int(os.environ.get('SMTP_PORT', '587'))
        timeout = float(os.environ.get('SMTP_TIMEOUT', '20'))
        if not host:
            raise ValueError('SMTP_HOST cannot be empty.')

        for attempt in range(2):
            sending_message = False
            try:
                if port == 465:
                    with smtplib.SMTP_SSL(
                        host, port, timeout=timeout,
                        context=ssl.create_default_context()
                    ) as server:
                        server.ehlo()
                        server.login(user, password)
                        sending_message = True
                        server.send_message(msg)
                else:
                    with smtplib.SMTP(host, port, timeout=timeout) as server:
                        server.ehlo()
                        server.starttls(context=ssl.create_default_context())
                        server.ehlo()
                        server.login(user, password)
                        sending_message = True
                        server.send_message(msg)

                _log.info('Email notification sent to %s (subject=%s)', to, msg['Subject'])
                return True
            except smtplib.SMTPServerDisconnected:
                # Retry a dropped connection during setup/login, but never resend
                # after send_message has started because that could duplicate mail.
                if attempt == 0 and not sending_message:
                    _log.warning('SMTP connection dropped before sending; reconnecting once.')
                    continue
                raise

        return False
    except Exception:
        _log.exception(
            'Email delivery failed for %s (host=%s, port=%s)',
            to, host, os.environ.get('SMTP_PORT', '587')
        )
        return False


def is_configured():
    return bool(os.environ.get('SMTP_USER', '').strip() and os.environ.get('SMTP_PASS', '').strip())


def send_email(to, subject, body, details=(), phone='', actions=(), owner_sender=False):
    """Queue an email; True means queued, not confirmed delivered."""
    recipient = (to or '').strip()
    if not recipient or recipient.lower().endswith('.local'):
        _log.info('Email skipped: recipient address is missing or is a temporary account.')
        return False
    if not is_valid_email_address(recipient):
        _log.info('Email skipped: recipient address is invalid.')
        return False
    user = os.environ.get('SMTP_USER', '').strip()
    password = os.environ.get('SMTP_PASS', '').replace(' ', '')
    if not user or not password:
        _log.warning('Email skipped: SMTP_USER or SMTP_PASS is not configured.')
        return False
    if os.environ.get('VERCEL'):
        return _deliver(recipient, str(subject), str(body), list(details), str(phone or ''), user, password, list(actions), bool(owner_sender))
    try:
        _pool.submit(_deliver, recipient, str(subject), str(body), list(details), str(phone or ''), user, password, list(actions), bool(owner_sender))
        _log.info('Email notification queued for %s.', recipient)
        return True
    except RuntimeError:
        _log.exception('Email notification could not be queued for %s.', recipient)
        return False
