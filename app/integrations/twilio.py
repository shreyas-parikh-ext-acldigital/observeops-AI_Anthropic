from __future__ import annotations
import re
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from app.integrations.base import Integration, ToolSpec, fmt_ts
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, TimeRange, ToolResult
from app.security import mask_phone

_ERR = {30001: "Queue overflow", 30002: "Account suspended", 30003: "Unreachable destination handset", 30004: "Message blocked", 30005: "Unknown destination handset",
        30006: "Landline or unreachable carrier", 30007: "Carrier violation (filtered)", 30008: "Unknown error", 21610: "Recipient unsubscribed (STOP)",
        21211: "Invalid 'To' number", 21614: "'To' number is not a valid mobile number"}


class Twilio(Integration):
    name = "twilio"
    def configured(self): return bool(self.s.twilio_account_sid and self.s.twilio_auth_token)
    def _http(self):
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP("https://api.twilio.com", auth=(self.s.twilio_account_sid, self.s.twilio_auth_token.get_secret_value()),
                                   timeout=self.s.http_timeout, retries=self.s.http_retries, transport=self.transport)
        return self._h
    async def aclose(self):
        if hasattr(self, "_h"): await self._h.aclose()
    async def _ping(self):
        d = await self._http().get(f"/2010-04-01/Accounts/{self.s.twilio_account_sid}.json"); return f"account status: {d.get('status')}"
    def specs(self):
        return [ToolSpec("failed_messages", "Failed/undelivered Twilio messages with error codes (phone numbers masked)", {"window": "time range", "limit": "max rows"}, self.failed_messages),
                ToolSpec("message_stats", "Message counts by status", {"window": "time range"}, self.message_stats)]

    async def _messages(self, window: TimeRange, max_pages: int = 5):
        sid = self.s.twilio_account_sid
        path, params, out = f"/2010-04-01/Accounts/{sid}/Messages.json", {"PageSize": 1000, "DateSent>": window.start.strftime("%Y-%m-%dT%H:%M:%SZ"), "DateSent<": window.end.strftime("%Y-%m-%dT%H:%M:%SZ")}, []
        for _ in range(max_pages):
            d = await self._http().get(path, params)
            out += d.get("messages", [])
            nxt = d.get("next_page_uri")
            if not nxt: return out, False
            path, params = nxt, None
        return out, True

    @staticmethod
    def _ts(m) -> datetime | None:
        s = m.get("date_sent") or m.get("date_created")
        try: return parsedate_to_datetime(s).astimezone(timezone.utc) if s else None
        except (TypeError, ValueError): return None

    async def failed_messages(self, window: TimeRange, limit: int = 200) -> ToolResult:
        msgs, capped = await self._messages(window)
        rows, ev, codes = [], [], Counter()
        for m in msgs:
            if m.get("status") not in ("failed", "undelivered"): continue
            t = self._ts(m)
            if t and not (window.start <= t <= window.end): continue
            code = m.get("error_code"); codes[code] += 1
            reason = m.get("error_message") or _ERR.get(int(code), "") if code else ""
            ch = "WhatsApp" if str(m.get("to", "")).startswith("whatsapp:") else "SMS/MMS"
            rows.append({"Message SID": m.get("sid"), "To": mask_phone(str(m.get("to", "")).replace("whatsapp:", "")), "Channel": ch, "Status": m.get("status"),
                         "Error code": code or "-", "Reason": reason or "-", "Time": fmt_ts(t, self.s.tz)})
            ev.append(Evidence("twilio", "event", f"Message {m.get('sid')} {m.get('status')} (error {code}: {reason})", t, severity="error", data={"error_code": code}))
        top = ", ".join(f"{c or 'none'}×{n}" for c, n in codes.most_common(5))
        warn = ["Result capped at 5 pages (5,000 messages); narrow the time window for completeness."] if capped else []
        return ToolResult("twilio.failed_messages", ["Message SID", "To", "Channel", "Status", "Error code", "Reason", "Time"], rows[:limit],
                          f"{len(rows)} failed/undelivered of {len(msgs)} messages in {window.label}" + (f" · top error codes: {top}" if top else ""), ev[:limit], warn, truncated=len(rows) > limit)

    async def message_stats(self, window: TimeRange) -> ToolResult:
        msgs, capped = await self._messages(window)
        c = Counter(m.get("status", "?") for m in msgs); total = sum(c.values()) or 1
        rows = [{"Status": k, "Count": v, "Share": f"{100 * v / total:.1f}%"} for k, v in c.most_common()]
        return ToolResult("twilio.message_stats", ["Status", "Count", "Share"], rows, f"{sum(c.values())} messages in {window.label}", [],
                          ["Capped at 5,000 messages."] if capped else [])
