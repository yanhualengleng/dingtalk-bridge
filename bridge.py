#!/usr/bin/env python3
"""DingTalk Stream bridge for GitHub Actions.

Receives robot messages over DingTalk Stream mode, forwards text messages
as JSON to MUSE_INBOX_URL (when set), and immediately replies
"收到，处理中" through the message's sessionWebhook.

Environment:
  DINGTALK_CLIENT_ID      app Client ID (identifier, not a secret)
  DINGTALK_CLIENT_SECRET  app Client Secret (from GitHub Secrets only)
  MUSE_INBOX_URL          optional HTTPS endpoint that receives forwarded
                          message JSON; empty means log only
  SMTP_USER               optional QQ mailbox used to email forwarded
                          messages to Muse Mail
  SMTP_AUTH_CODE          QQ mail SMTP authorization code (GitHub Secret)
  MAIL_TO                 Muse Mail address receiving forwarded mail
  BRIDGE_RUNTIME_SECONDS  optional override of the self-exit deadline

The process exits with code 0 after ~5h40m so a scheduled Actions run can
take over before the 6-hour job limit.
"""

import json
import logging
import os
import sys
import threading
import urllib.request
import urllib.error
import smtplib
import imaplib
import email
from email.header import decode_header
import time
import urllib.parse
from email.message import EmailMessage

logger = logging.getLogger("dingtalk-bridge")

DEFAULT_RUNTIME_SECONDS = 5 * 3600 + 40 * 60  # 5h40m
ACK_TEXT = "收到，处理中"
LAST_SESSION = {"webhook": "", "expires": 0}
UNSUPPORTED_TEXT = "暂不支持这种消息类型，请发文字。"


def parse_message(raw):
    """Normalize a DingTalk chatbot callback payload (dict or JSON str).

    Returns a plain dict; never raises on missing fields.
    """
    if isinstance(raw, (str, bytes)):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raw = {}
    text = ""
    text_obj = raw.get("text")
    if isinstance(text_obj, dict):
        text = str(text_obj.get("content") or "").strip()
    return {
        "msgtype": raw.get("msgtype") or "",
        "text": text,
        "senderNick": raw.get("senderNick") or "",
        "senderId": raw.get("senderId") or "",
        "senderStaffId": raw.get("senderStaffId") or "",
        "conversationId": raw.get("conversationId") or "",
        "conversationType": raw.get("conversationType") or "",
        "conversationTitle": raw.get("conversationTitle") or "",
        "msgId": raw.get("msgId") or "",
        "createAt": raw.get("createAt"),
        "sessionWebhook": raw.get("sessionWebhook") or "",
        "sessionWebhookExpiredTime": raw.get("sessionWebhookExpiredTime"),
        "robotCode": raw.get("robotCode") or "",
    }


def build_forward_payload(message):
    """Build the JSON payload forwarded to MUSE_INBOX_URL."""
    return {
        "source": "dingtalk-stream",
        "msgtype": message["msgtype"],
        "text": message["text"],
        "sender": {
            "nick": message["senderNick"],
            "senderId": message["senderId"],
            "staffId": message["senderStaffId"],
        },
        "conversationId": message["conversationId"],
        "conversationType": message["conversationType"],
        "conversationTitle": message["conversationTitle"],
        "msgId": message["msgId"],
        "createAt": message["createAt"],
        "sessionWebhook": message["sessionWebhook"],
        "sessionWebhookExpiredTime": message["sessionWebhookExpiredTime"],
        "robotCode": message["robotCode"],
    }


def forward_payload(payload, inbox_url, timeout=15):
    """POST payload JSON to inbox_url. Returns True on HTTP 2xx."""
    if not inbox_url:
        logger.info("MUSE_INBOX_URL empty, log only: %s",
                    json.dumps(payload, ensure_ascii=False))
        return False
    request = urllib.request.Request(
        inbox_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            ok = 200 <= response.status < 300
            logger.info("forwarded msgId=%s status=%s", payload.get("msgId"),
                        response.status)
            return ok
    except Exception as exc:  # keep the bridge alive on forward failure
        logger.error("forward failed msgId=%s error=%s", payload.get("msgId"), exc)
        return False


def forward_email(payload, smtp_user, smtp_auth_code, mail_to, smtp_host="smtp.qq.com", timeout=30):
    """Email the forwarded message to Muse Mail via QQ SMTP."""
    if not (smtp_user and smtp_auth_code and mail_to):
        return False
    msg = EmailMessage()
    msg["From"] = smtp_user
    msg["To"] = mail_to
    msg["Subject"] = "[钉钉转发] " + (payload.get("text") or "")[:60]
    body = (
        "这是 Lao 通过钉钉「小迪助手」发来的消息，请处理后把结果同步到钉钉群，"
        "并在聊天里留记录。\n\n"
        f"消息内容：{payload.get('text','')}\n"
        f"发送者：{payload.get('sender',{}).get('nick','')}\n"
        f"会话：{payload.get('conversationTitle','')}\n"
        f"msgId：{payload.get('msgId','')}\n"
    )
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL(smtp_host, 465, timeout=timeout) as smtp:
            smtp.login(smtp_user, smtp_auth_code)
            smtp.send_message(msg)
        logger.info("emailed msgId=%s to=%s", payload.get("msgId"), mail_to)
        return True
    except Exception as exc:
        logger.error("email forward failed msgId=%s error=%s",
                     payload.get("msgId"), exc)
        return False


def reply_text(session_webhook, text, timeout=15):
    """Reply through the session webhook. Returns True on HTTP 2xx."""
    if not session_webhook:
        logger.warning("no sessionWebhook, cannot reply")
        return False
    body = json.dumps(
        {"msgtype": "text", "text": {"content": text}},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        session_webhook,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300
    except Exception as exc:
        logger.error("reply failed error=%s", exc)
        return False


def forward_direct(payload, queue_url, push_token, timeout=10):
    """POST inbound message to Muse queue server /inbound. True on 2xx."""
    if not (queue_url and push_token):
        return False
    request = urllib.request.Request(
        queue_url.rstrip("/") + "/inbound",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "X-Push-Token": push_token,
                 "ngrok-skip-browser-warning": "1"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            ok = 200 <= response.status < 300
            logger.info("direct inbound msgId=%s status=%s",
                        payload.get("msgId"), response.status)
            return ok
    except Exception as exc:
        logger.error("direct inbound failed msgId=%s error=%s",
                     payload.get("msgId"), exc)
        return False


def handle_message(raw, inbox_url, email_cfg=None, direct_cfg=None):
    """Handle one raw callback payload. Returns the forward payload or None."""
    message = parse_message(raw)
    logger.info("received msgtype=%s sender=%s conversation=%s",
                message["msgtype"], message["senderNick"],
                message["conversationId"])
    if message["msgtype"] != "text" or not message["text"]:
        logger.info("unsupported message type: %s", message["msgtype"])
        reply_text(message["sessionWebhook"], UNSUPPORTED_TEXT)
        return None
    if message["sessionWebhook"]:
        LAST_SESSION["webhook"] = message["sessionWebhook"]
        LAST_SESSION["expires"] = message["sessionWebhookExpiredTime"] or 0
    payload = build_forward_payload(message)
    direct_ok = False
    if direct_cfg:
        direct_ok = forward_direct(payload, direct_cfg.get("queue_url", ""),
                                   direct_cfg.get("push_token", ""))
    if not direct_ok:
        # Email fallback only when direct delivery failed (avoid duplicates).
        forward_payload(payload, inbox_url)
        if email_cfg:
            forward_email(payload, email_cfg.get("user", ""),
                          email_cfg.get("auth_code", ""),
                          email_cfg.get("mail_to", ""),
                          email_cfg.get("host", "smtp.qq.com"))
        reply_text(message["sessionWebhook"], ACK_TEXT)
    return payload


def get_access_token(client_id, client_secret, timeout=15):
    req = urllib.request.Request(
        "https://api.dingtalk.com/v1.0/oauth2/accessToken",
        data=json.dumps({"appKey": client_id, "appSecret": client_secret}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode()).get("accessToken", "")


def send_group_message(client_id, client_secret, conversation_id, text, timeout=15):
    token = get_access_token(client_id, client_secret, timeout)
    if not token:
        return False
    body = {
        "robotCode": client_id,
        "openConversationId": conversation_id,
        "msgKey": "sampleMarkdown",
        "msgParam": json.dumps({"title": text[:40], "text": text}, ensure_ascii=False),
    }
    req = urllib.request.Request(
        "https://api.dingtalk.com/v1.0/robot/groupMessages/send",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "x-acs-dingtalk-access-token": token}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            logger.info("group send status=%s", r.status)
            return 200 <= r.status < 300
    except urllib.error.HTTPError as exc:
        logger.error("group send failed status=%s body=%s", exc.code,
                     exc.read().decode("utf-8", "replace")[:500])
        return False
    except Exception as exc:
        logger.error("group send failed error=%s", exc)
        return False


def outbound_loop(client_id, client_secret, conversation_id, smtp_user, auth_code):
    """Persistent IMAP connection; poll search every 5s, delete push mails."""
    imap = None
    while True:
        try:
            if imap is None:
                imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
                imap.login(smtp_user, auth_code)
                imap.select("INBOX")
                logger.info("outbound imap connected")
            _, data = imap.search(None, 'UNSEEN SUBJECT "dingtalk-push"')
            for num in (data[0].split() if data and data[0] else []):
                _, msg_data = imap.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        if part.get_content_type() == "text/plain":
                            body = part.get_payload(decode=True).decode("utf-8", "replace")
                            break
                else:
                    body = msg.get_payload(decode=True).decode("utf-8", "replace")
                if body.strip():
                    sent = False
                    if LAST_SESSION["webhook"]:
                        sent = reply_text(LAST_SESSION["webhook"], body.strip())
                        logger.info("session webhook send ok=%s", sent)
                    if not sent:
                        send_group_message(client_id, client_secret,
                                           conversation_id, body.strip())
                imap.store(num, "+FLAGS", "\\Deleted")
            imap.expunge()
        except Exception as exc:
            logger.error("outbound poll failed error=%s", exc)
            try:
                if imap:
                    imap.logout()
            except Exception:
                pass
            imap = None
            time.sleep(15)
        time.sleep(5)


def outbound_loop_queue(client_id, client_secret, conversation_id,
                        queue_url, push_token):
    """Long-poll the Muse push queue (ngrok inbound); send to DingTalk.

    queue_url is the public base URL of the queue server; the token is
    passed as a query param the server checks. Falls back to the session
    webhook first, then the group robot API, same as the IMAP loop.
    """
    url = queue_url.rstrip("/") + "/next?token=" + urllib.parse.quote(push_token)
    while True:
        try:
            req = urllib.request.Request(
                url, headers={"ngrok-skip-browser-warning": "1"})
            with urllib.request.urlopen(req, timeout=40) as r:
                if r.status == 204:
                    continue
                body = r.read().decode("utf-8", "replace").strip()
            if body:
                sent = False
                if LAST_SESSION["webhook"]:
                    sent = reply_text(LAST_SESSION["webhook"], body)
                    logger.info("queue session webhook send ok=%s", sent)
                if not sent:
                    send_group_message(client_id, client_secret,
                                       conversation_id, body)
        except Exception as exc:
            logger.error("queue long-poll failed error=%s", exc)
            time.sleep(10)


def schedule_self_exit(seconds):
    def _exit():
        logger.info("runtime limit reached (%ss), exiting 0 for next run", seconds)
        os._exit(0)

    timer = threading.Timer(seconds, _exit)
    timer.daemon = True
    timer.start()
    return timer


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    client_id = os.environ.get("DINGTALK_CLIENT_ID", "").strip()
    client_secret = os.environ.get("DINGTALK_CLIENT_SECRET", "").strip()
    inbox_url = os.environ.get("MUSE_INBOX_URL", "").strip()
    email_cfg = {
        "user": os.environ.get("SMTP_USER", "").strip(),
        "auth_code": os.environ.get("SMTP_AUTH_CODE", "").strip(),
        "mail_to": os.environ.get("MAIL_TO", "").strip(),
        "host": os.environ.get("SMTP_HOST", "smtp.qq.com").strip(),
    }
    if not client_id or not client_secret:
        logger.error("DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET not set")
        return 2

    runtime = int(os.environ.get("BRIDGE_RUNTIME_SECONDS",
                                 DEFAULT_RUNTIME_SECONDS))
    schedule_self_exit(runtime)
    logger.info("starting DingTalk Stream bridge, self-exit in %ss, "
                "inbox forwarding %s", runtime,
                "on" if (inbox_url or email_cfg["auth_code"]) else "off (log only)")

    # Imported lazily so unit tests can import this module without the SDK.
    import dingtalk_stream
    from dingtalk_stream import AckMessage

    direct_cfg = {
        "queue_url": os.environ.get("PUSH_QUEUE_URL", "").strip(),
        "push_token": os.environ.get("PUSH_TOKEN", "").strip(),
    }

    class BridgeHandler(dingtalk_stream.ChatbotHandler):
        async def process(self, callback_message):
            try:
                handle_message(callback_message.data, inbox_url, email_cfg,
                               direct_cfg)
            except Exception:
                logger.exception("failed to handle message")
            return AckMessage.STATUS_OK, "ok"

    conversation_id = os.environ.get("DINGTALK_GROUP_CONVERSATION_ID", "").strip()
    queue_url = os.environ.get("PUSH_QUEUE_URL", "").strip()
    push_token = os.environ.get("PUSH_TOKEN", "").strip()
    if conversation_id and queue_url and push_token:
        threading.Thread(target=outbound_loop_queue, daemon=True, args=(
            client_id, client_secret, conversation_id,
            queue_url, push_token)).start()
        logger.info("outbound push queue long-poll on")
    elif conversation_id and email_cfg["auth_code"]:
        threading.Thread(target=outbound_loop, daemon=True, args=(
            client_id, client_secret, conversation_id,
            email_cfg["user"], email_cfg["auth_code"])).start()
        logger.info("outbound push polling on")
    credential = dingtalk_stream.Credential(client_id, client_secret)
    client = dingtalk_stream.DingTalkStreamClient(credential)
    client.register_callback_handler(
        dingtalk_stream.chatbot.ChatbotMessage.TOPIC, BridgeHandler())
    client.start_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
