#!/usr/bin/env python3
"""IELTS chunk pusher for Telegram.

Runs as a one-shot "tick" (GitHub Actions calls it every 30 minutes):
  1. read new Telegram messages (replies with Troy's sentences, commands)
  2. give feedback on sentences (Gemini free tier, optional)
  3. push the next chunk if one is due this hour (Asia/Taipei)
  4. send the evening review / Sunday weekly report when due
State lives in data/state.json and is committed back to the repo.

Only the standard library is used, so there is nothing to install.
"""
import argparse
import datetime as dt
import html
import json
import os
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CHUNKS_PATH = os.path.join(DATA, "chunks.json")
STATE_PATH = os.path.join(DATA, "state.json")
CONFIG_PATH = os.path.join(ROOT, "config.json")

DRY_RUN = False


# ---------------------------------------------------------------- utilities
def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def http_json(url, payload=None, timeout=30):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def esc(s):
    return html.escape(str(s), quote=False)


# ---------------------------------------------------------------- telegram
class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, **params):
        if DRY_RUN and method != "getUpdates":
            print(f"[dry-run] {method}: {params.get('text', params)}\n")
            return {"ok": True, "result": {"message_id": random.randint(10**6, 10**7)}}
        return http_json(self.base + method, params)

    def send(self, chat_id, text, reply_to=None):
        p = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
             "disable_web_page_preview": True}
        if reply_to:
            p["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        res = self.call("sendMessage", **p)
        return res.get("result", {}).get("message_id")

    def updates(self, offset):
        return self.call("getUpdates", offset=offset, timeout=0,
                         allowed_updates=["message"]).get("result", [])


# ---------------------------------------------------------------- gemini
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/"


def pick_gemini_model(key):
    """Pick the newest plain 'flash' text model the key can use.
    Model names change often, so we ask the API instead of hard-coding one."""
    forced = os.environ.get("GEMINI_MODEL", "").strip()
    if forced:
        return forced
    res = http_json(GEMINI_BASE + "models?pageSize=200&key=" + urllib.parse.quote(key))
    best = None
    for m in res.get("models", []):
        name = m.get("name", "")  # e.g. models/gemini-3.6-flash
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if not re.search(r"gemini-[\d.]+-flash", name):
            continue
        if re.search(r"image|tts|audio|live|embed|thinking|exp", name):
            continue
        ver = tuple(int(x) for x in re.findall(r"gemini-([\d.]+)", name)[0].split(".") if x)
        lite = "lite" in name
        preview = "preview" in name
        score = (not preview, not lite, ver)
        if best is None or score > best[0]:
            best = (score, name.split("/", 1)[1])
    if not best:
        raise RuntimeError("no usable Gemini flash model found for this key")
    return best[1]


FEEDBACK_PROMPT = """You are a patient, precise IELTS tutor for a Taiwanese learner (target band 7.5).
He was given this lexical chunk to practise:
  chunk: {en}
  meaning (zh): {zh}
  model example: {example}
He wrote this sentence (attempt #{attempt} with this chunk):
  "{sentence}"

Judge ONLY what is in his sentence. Do not invent errors. A sentence that is natural and correct
must be judged correct even if you would phrase it differently.
Check: grammar, collocation, word choice, and whether the chunk is used correctly and naturally.

Return JSON:
{{
 "uses_chunk": true/false,          // the chunk (or a correct inflected form) appears
 "correct": true/false,             // no real errors; natural enough for band 7+ writing/speaking
 "issues": [                        // empty if correct
   {{"span": "exact words copied from his sentence", "type": "grammar|collocation|word choice|chunk usage|naturalness",
     "hint": "Traditional Chinese hint that points to the problem WITHOUT giving the corrected words"}}
 ],
 "better": "one natural, band-8 version of HIS idea (keep his meaning, use the chunk)",
 "why_zh": "1-2 sentences in Traditional Chinese explaining the main change in 'better'"
}}"""


def gemini_feedback(key, model, item, sentence, attempt):
    prompt = FEEDBACK_PROMPT.format(en=item["en"], zh=item["zh"], example=item["example"],
                                    sentence=sentence.replace('"', "'"), attempt=attempt)
    url = GEMINI_BASE + f"models/{model}:generateContent?key=" + urllib.parse.quote(key)
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    res = http_json(url, body, timeout=60)
    text = res["candidates"][0]["content"]["parts"][0]["text"]
    fb = json.loads(text)
    fb.setdefault("issues", [])
    return fb


# ---------------------------------------------------------------- formatting
STOP = {"a", "an", "the", "of", "to", "in", "on", "be", "is", "it", "that", "and", "or", "by", "for", "with", "x", "sb", "someone", "one's"}


def blank_example(item):
    """Turn the example into a fill-in: hide the words that belong to the chunk."""
    ex = item["example"]
    pat = re.escape(item["en"]).replace(r"…", ".*?")
    m = re.search(pat, ex, re.I)
    if m:
        return ex[:m.start()] + "＿＿＿＿" + ex[m.end():]
    keys = [w.lower() for w in re.findall(r"[A-Za-z'-]+", item["en"]) if w.lower() not in STOP]
    def hit(w):
        w = w.lower()
        return any(w == k or (len(k) > 3 and w.startswith(k[:-1])) for k in keys)
    words = ex.split(" ")
    out = []
    for w in words:
        core = re.sub(r"[^A-Za-z'-]", "", w)
        trail = w[len(w.rstrip(".,;:!?")):]
        if core and hit(core):
            if out and out[-1].startswith("＿＿＿＿") and not out[-1][4:]:
                out[-1] = "＿＿＿＿" + trail
            else:
                out.append("＿＿＿＿" + trail)
        else:
            out.append(w)
    return " ".join(out)


def fmt_push(item, n_today, n_total):
    cols = "、".join(esc(c) for c in item["collocations"])
    tags = " ".join(esc(t) for t in item["tags"])
    return (
        f"🧩 <b>{esc(item['en'])}</b>\n"
        f"　{esc(item['zh'])}　<i>#{item['id']}｜{tags}｜今天第 {n_today}/{n_total} 個</i>\n\n"
        f"🔗 相關：{cols}\n"
        f"⚠️ {esc(item['note'])}\n\n"
        f"📝 <b>填空</b>（在腦中填完再點開答案）：\n"
        f"{esc(blank_example(item))}\n"
        f"答案：<tg-spoiler>{esc(item['example'])}</tg-spoiler>\n\n"
        f"✍️ <i>回覆這則訊息，用它造一句「你自己的」句子。</i>"
    )


def fmt_feedback(item, fb, attempt, reveal):
    lines = []
    if fb.get("correct") and fb.get("uses_chunk"):
        lines.append(f"✅ 正確，<b>{esc(item['en'])}</b> 用出來了，已標記為「會用」。")
        if fb.get("better"):
            lines.append(f"\n更道地的版本（參考就好）：\n<i>{esc(fb['better'])}</i>")
            if fb.get("why_zh"):
                lines.append(esc(fb["why_zh"]))
        return "\n".join(lines)

    if not fb.get("uses_chunk"):
        lines.append(f"🔍 這句沒有用到 <b>{esc(item['en'])}</b>（或用法變形不對）。")
    issues = fb.get("issues") or []
    if issues:
        lines.append(f"🔍 有 {len(issues)} 個地方要再想想：")
        for i, iss in enumerate(issues, 1):
            lines.append(f"{i}. 「<u>{esc(iss.get('span', ''))}</u>」（{esc(iss.get('type', ''))}）"
                         f"→ {esc(iss.get('hint', ''))}")
    if reveal:
        lines.append(f"\n💡 參考版本：\n<i>{esc(fb.get('better', ''))}</i>")
        if fb.get("why_zh"):
            lines.append(esc(fb["why_zh"]))
        lines.append("\n比對一下差在哪，然後再回覆一次你自己的新句子。")
    else:
        lines.append("\n先自己改，改好直接回覆這則訊息再丟一次。想直接看答案就傳 /ans")
    return "\n".join(lines)


# ---------------------------------------------------------------- core
class Bot:
    def __init__(self, now):
        self.cfg = load_json(CONFIG_PATH, {})
        self.tz = ZoneInfo(self.cfg.get("timezone", "Asia/Taipei"))
        self.now = now.astimezone(self.tz)
        self.today = self.now.date().isoformat()
        self.chunks = load_json(CHUNKS_PATH, {"items": []})["items"]
        self.by_id = {c["id"]: c for c in self.chunks}
        self.state = load_json(STATE_PATH, {})
        s = self.state
        s.setdefault("version", 1)
        s.setdefault("cursor", 0)
        s.setdefault("last_update_id", 0)
        s.setdefault("days", {})
        s.setdefault("items", {})
        s.setdefault("msg_map", {})
        s.setdefault("last_chunk", None)
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if not token:
            sys.exit("TELEGRAM_BOT_TOKEN is not set")
        self.tg = Telegram(token)
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.gkey = os.environ.get("GEMINI_API_KEY", "").strip()
        self._model = None

    # -- state helpers
    def day(self, d=None):
        return self.state["days"].setdefault(d or self.today, {"pushed": [], "review": False, "weekly": False})

    def rec(self, cid):
        return self.state["items"].setdefault(cid, {"status": "new", "attempts": []})

    def remember_msg(self, mid, cid):
        if mid:
            self.state["msg_map"][str(mid)] = cid
            # keep the map small
            if len(self.state["msg_map"]) > 600:
                for k in sorted(self.state["msg_map"], key=int)[:200]:
                    del self.state["msg_map"][k]

    def send(self, text, reply_to=None, cid=None):
        mid = self.tg.send(self.chat_id, text, reply_to)
        if cid:
            self.remember_msg(mid, cid)
        return mid

    def model(self):
        if self._model is None:
            self._model = pick_gemini_model(self.gkey)
            print("Gemini model:", self._model)
        return self._model

    # -- incoming
    def poll(self):
        ups = self.tg.updates(self.state["last_update_id"] + 1)
        for u in ups:
            self.state["last_update_id"] = max(self.state["last_update_id"], u["update_id"])
            msg = u.get("message")
            if not msg or "text" not in msg:
                continue
            chat = str(msg["chat"]["id"])
            if not self.chat_id:
                # setup mode: tell whoever writes what their chat id is
                self.tg.send(chat, f"你的 chat id 是 <code>{chat}</code>\n把它存成 GitHub secret <b>TELEGRAM_CHAT_ID</b>。")
                continue
            if chat != self.chat_id:
                continue  # ignore strangers
            self.handle(msg)

    def handle(self, msg):
        text = msg["text"].strip()
        mid = msg["message_id"]
        if text.startswith("/"):
            cmd = text.split()[0].split("@")[0].lower()
            arg = text[len(text.split()[0]):].strip()
            return self.command(cmd, arg, mid)
        cid = None
        rt = msg.get("reply_to_message")
        if rt:
            cid = self.state["msg_map"].get(str(rt["message_id"]))
        cid = cid or self.state.get("last_chunk")
        if not cid or cid not in self.by_id:
            return self.send("我不確定你在練哪個語塊 🤔 請直接「回覆」那則單字訊息再傳一次。", mid)
        self.feedback(cid, text, mid)

    def feedback(self, cid, sentence, mid, reveal_only=False):
        item = self.by_id[cid]
        r = self.rec(cid)
        attempt = len(r["attempts"]) + 1
        entry = {"at": self.now.isoformat(timespec="minutes"), "text": sentence}
        r["attempts"].append(entry)
        self.state["last_chunk"] = cid
        if not self.gkey:
            entry["verdict"] = "pending"
            r["status"] = "tried" if r["status"] != "used" else "used"
            return self.send("📝 已記下，週報時一起檢討。（還沒設定 GEMINI_API_KEY，所以暫時沒有即時回饋）", mid, cid)
        try:
            fb = gemini_feedback(self.gkey, self.model(), item, sentence, attempt)
        except Exception as e:  # noqa: BLE001 - never lose the sentence
            print("gemini error:", repr(e))
            entry["verdict"] = "pending"
            return self.send("📝 已記下。批改服務這次沒回應，下次一起看。", mid, cid)
        ok = bool(fb.get("correct") and fb.get("uses_chunk"))
        entry["verdict"] = "correct" if ok else "issues"
        entry["feedback"] = fb
        if ok:
            r["status"] = "used"
            r["used_at"] = r.get("used_at") or entry["at"]
        elif r["status"] != "used":
            r["status"] = "tried"
        reveal = attempt >= 2
        self.send(fmt_feedback(item, fb, attempt, reveal), mid, cid)

    def command(self, cmd, arg, mid):
        if cmd in ("/start", "/help"):
            return self.send(
                "我每小時推一個寫作／口說用語塊，晚上推複習。\n\n"
                "✍️ 直接<b>回覆</b>單字訊息造句 → 我先只標出問題，你自己改；第二次會給參考版本。\n"
                "/ans　看上一句的參考版本\n/quiz　隨機抽一個學過的語塊考你\n"
                "/next　多推一個新語塊\n/stats　看進度（學過 vs 真的用出來）", mid)
        if cmd == "/ans":
            cid = self.state.get("last_chunk")
            r = self.state["items"].get(cid or "", {})
            fbs = [a for a in r.get("attempts", []) if a.get("feedback")]
            if not fbs:
                return self.send("還沒有可以看答案的句子。先回覆一個語塊造句吧。", mid)
            fb = fbs[-1]["feedback"]
            return self.send(f"💡 參考版本：\n<i>{esc(fb.get('better', ''))}</i>\n{esc(fb.get('why_zh', ''))}", mid, cid)
        if cmd == "/quiz":
            return self.quiz(mid)
        if cmd == "/next":
            return self.push(extra=True)
        if cmd == "/stats":
            return self.send(self.stats_text(), mid)
        return self.send("不認得這個指令，傳 /help 看看有哪些。", mid)

    # -- outgoing
    def due_count(self):
        hours = self.cfg.get("push_hours", list(range(9, 17)))
        return sum(1 for h in hours if h <= self.now.hour)

    def push(self, extra=False):
        d = self.day()
        if not extra and len(d["pushed"]) >= self.due_count():
            return
        cur = self.state["cursor"]
        if cur >= len(self.chunks):
            if not d.get("bank_empty_warned"):
                d["bank_empty_warned"] = True
                self.send("📭 題庫推完了！請在 data/chunks.json 加新語塊（或請 Claude 幫你擴充）。改推複習題。")
            return self.quiz(None)
        item = self.chunks[cur]
        n_total = len(self.cfg.get("push_hours", list(range(9, 17))))
        mid = self.send(fmt_push(item, len(d["pushed"]) + 1, n_total), cid=item["id"])
        self.state["cursor"] = cur + 1
        d["pushed"].append(item["id"])
        r = self.rec(item["id"])
        r["status"] = r["status"] if r["status"] != "new" else "sent"
        r["sent_at"] = self.now.isoformat(timespec="minutes")
        self.state["last_chunk"] = item["id"]

    def pool_not_used(self):
        return [cid for cid, r in self.state["items"].items()
                if r["status"] in ("sent", "tried") and cid in self.by_id]

    def quiz(self, mid):
        pool = self.pool_not_used() or [c for c in self.state["items"] if c in self.by_id]
        if not pool:
            return self.send("還沒有學過的語塊可以考。", mid)
        cid = random.choice(pool)
        it = self.by_id[cid]
        text = (f"🎯 <b>快問</b>：用英文怎麼說「{esc(it['zh'])}」？\n"
                f"答案：<tg-spoiler>{esc(it['en'])}</tg-spoiler>\n\n"
                f"<i>回覆這則訊息造一句，用出來就算「會用」。</i>")
        self.send(text, mid, cid)
        self.state["last_chunk"] = cid

    def evening_review(self):
        d = self.day()
        if d["review"] or self.now.hour < self.cfg.get("review_hour", 21):
            return
        d["review"] = True
        picks = []
        for back in (0, 1, 3, 7):  # today + spaced repetition days
            day = (self.now.date() - dt.timedelta(days=back)).isoformat()
            for cid in self.state["days"].get(day, {}).get("pushed", []):
                if self.state["items"].get(cid, {}).get("status") != "used" and cid not in picks:
                    picks.append(cid)
        picks = picks[: self.cfg.get("review_max", 6)]
        if picks:
            random.shuffle(picks)
            lines = ["🌙 <b>今晚複習</b>：今天和前幾天的語塊，順序打亂了，填完再點開答案\n"]
            for i, cid in enumerate(picks, 1):
                it = self.by_id[cid]
                lines.append(f"{i}. {esc(blank_example(it))}\n　→ <tg-spoiler>{esc(it['en'])}</tg-spoiler>")
            lines.append("\n<i>挑一個回覆我造句，或傳 /quiz 再抽一題。</i>")
            self.send("\n".join(lines))
        if self.now.weekday() == 6 and not d["weekly"]:
            d["weekly"] = True
            self.send(self.weekly_text())

    def stats_text(self):
        items = self.state["items"]
        sent = [c for c, r in items.items() if r["status"] != "new"]
        used = [c for c, r in items.items() if r["status"] == "used"]
        tried = [c for c, r in items.items() if r["status"] == "tried"]
        return (f"📊 學過 {len(sent)} 個｜✅ 用出來 {len(used)} 個｜✍️ 試過但還沒對 {len(tried)} 個\n"
                f"📦 學過還沒用出來：{len(sent) - len(used)} 個\n"
                f"題庫剩 {len(self.chunks) - self.state['cursor']} 個新語塊")

    def weekly_text(self):
        start = self.now.date() - dt.timedelta(days=6)
        week_days = [(start + dt.timedelta(days=i)).isoformat() for i in range(7)]
        pushed = [c for d in week_days for c in self.state["days"].get(d, {}).get("pushed", [])]
        attempts = [(cid, a) for cid, r in self.state["items"].items() for a in r["attempts"]
                    if a["at"][:10] in week_days]
        used_week = {cid for cid, a in attempts if a.get("verdict") == "correct"}
        types = {}
        for _, a in attempts:
            for iss in (a.get("feedback") or {}).get("issues", []):
                types[iss.get("type", "?")] = types.get(iss.get("type", "?"), 0) + 1
        top = "、".join(f"{k}×{v}" for k, v in sorted(types.items(), key=lambda x: -x[1])[:3]) or "—"
        unused = [self.by_id[c]["en"] for c in pushed if self.state["items"].get(c, {}).get("status") != "used"]
        return (f"📅 <b>本週小結</b>（{week_days[0]} ~ {week_days[-1]}）\n"
                f"新學 {len(pushed)} 個｜造句 {len(attempts)} 次｜新用出來 {len(used_week)} 個\n"
                f"最常卡的錯誤類型：{esc(top)}\n\n"
                f"本週學了但還沒用出來（下週優先用）：\n" +
                ("\n".join(f"• {esc(e)}" for e in unused[:12]) or "（全部都用出來了 👏）") +
                ("\n…" if len(unused) > 12 else ""))

    def tick(self):
        self.poll()
        if self.chat_id:
            self.push()
            self.evening_review()
        self.state["updated_at"] = self.now.isoformat(timespec="minutes")
        save_json(STATE_PATH, self.state)


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print messages instead of sending")
    ap.add_argument("--now", help="pretend time, ISO format with offset (testing)")
    args = ap.parse_args()
    DRY_RUN = args.dry_run
    now = dt.datetime.fromisoformat(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    Bot(now).tick()


if __name__ == "__main__":
    main()
