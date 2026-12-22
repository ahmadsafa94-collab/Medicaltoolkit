"""
Voice for patient cases, the admin's private trial (case_voice.py, webapp/voice.js; owner, 22 Dec 2026).
  1. only the admin: everyone else gets 403 and an app that knows nothing of it; without the key the admin is told;
  2. voices match the patient; a WAV is checked, sent to Google as expected and becomes text; only the patient's words are
     spoken, once per line; Google's refusals and silence have a clear message; the cost is counted;
  3. in the browser: record, check the text, send, hear the answer; findings aren't spoken; replay; mute; mic refused.
Google is a stub here. Run: python test_case_voice.py (prints "CASE VOICE OK"). VOICE_SHOTS=dir saves screenshots.
"""
import base64
import http.server
import json
import os
import shutil
import struct
import threading

os.environ["ADMIN_WEB_USERNAMES"] = "boss"

import test_web_start as ws  # noqa: E402

import accounts
import case_practice
import case_voice
import cost_ledger
import library
import httpx

SHOTS = os.environ.get("VOICE_SHOTS")
HEARD, SPOKEN, FAIL = [], [], {}


def _wav(seconds=1.0, rate=16000):
    data = b"\x01\x02" * int(seconds * rate)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


class _Google(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["X-Goog-Api-Key"] == "k1"
        code, out = 200, {}
        if FAIL.get("code"):
            code, out = FAIL["code"], {"error": {"message": "Cloud Speech-to-Text API has not been used in project 1"}}
        elif self.path == "/listen":
            HEARD.append(body)
            out = {} if FAIL.get("silent") else {"results": [{"alternatives": [{"transcript": "Where is the pain?"}]},
                                                             {"alternatives": [{"transcript": " Does it spread?"}]}]}
        else:
            SPOKEN.append(body)
            out = {"audioContent": base64.b64encode(_wav(0.3)).decode()}       # any sound a browser plays
        raw = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


HIDDEN = {"patient": {"name": "Mary", "age": "71 years", "sex": "female"}, "setting": "Emergency department, evening",
          "opening": "I've had this pain in my chest since last night.", "history": "h", "vitals": "v", "examination": "e",
          "investigations": [], "diagnosis": "SECRET", "differentials": [], "management": "m", "key_questions": [], "teaching_points": []}


def _case(uid, book="b1", language="English"):
    return case_practice._start(uid, book, "Book", {"title": "Chest pain", "start_page": 1, "end_page": 2}, "student", language, HIDDEN, None)["id"]


def _refused(fn, *args, text):
    try:
        fn(*args)
    except case_voice.VoiceError as e:
        assert text in str(e), str(e)
        return
    raise AssertionError("should have been refused")


def check_server(uid):
    for sex, age, voice in (("female", "71 years", "Gacrux"), ("Female", "30", "Kore"), ("male", "6 months", "Puck"),
                            ("male", "45 years", "Charon"), ("male", "80 years", "Algenib"), ("female", "", "Kore")):
        assert case_voice.voice_for({"sex": sex, "age": age}) == voice, (sex, age)
    cid = _case(uid)
    os.environ.pop("GOOGLE_SPEECH_KEY", None)
    assert case_voice.state(True) == "setup" and case_voice.state(False) is None
    _refused(case_voice.listen, uid, cid, _wav(), text="GOOGLE_SPEECH_KEY")
    os.environ["GOOGLE_SPEECH_KEY"] = "k1"
    assert case_voice.state(True) == "on" and case_voice.state(False) is None
    assert case_voice.listen(uid, cid, _wav(30)) == "Where is the pain? Does it spread?"
    sent = HEARD[-1]
    assert sent["config"]["encoding"] == "LINEAR16" and sent["config"]["sampleRateHertz"] == 16000 and "SECRET" not in json.dumps(sent)
    assert len(base64.b64decode(sent["audio"]["content"])) == 30 * 32000
    assert abs(case_voice.cost(cid) - 0.012) < 1e-6
    for bad, text in ((b"", "couldn't be read"), (b"x" * 5000, "couldn't be read"), (_wav(1, 8000), "couldn't be read"),
                      (_wav(0.1), "too short"), (_wav(60), "under 40")):
        _refused(case_voice.listen, uid, cid, bad, text=text)
    FAIL["silent"] = True
    _refused(case_voice.listen, uid, cid, _wav(), text="couldn't hear")
    FAIL.clear()
    case = case_practice.load(uid, cid)
    case["messages"] = [{"role": "student", "text": "q"}, {"role": "patient", "text": "**Here**, in the middle."},
                        {"role": "student", "text": "ECG"}, {"role": "finding", "text": "ST elevation"}]
    assert case_voice.speak(uid, case, 0) and case_voice.speak(uid, case, 2)
    assert [s["input"]["text"] for s in SPOKEN] == [HIDDEN["opening"], "Here, in the middle."]
    assert SPOKEN[0]["voice"] == {"languageCode": "en-US", "name": "en-US-Chirp3-HD-Gacrux"} and SPOKEN[0]["audioConfig"]["audioEncoding"] == "MP3"
    spent = case_voice.cost(cid)
    case_voice.speak(uid, case, 2)
    assert len(SPOKEN) == 2 and case_voice.cost(cid) == spent                # heard again: no new call, no cost
    for i in (1, 3, 4, 5, 99):
        _refused(case_voice.speak, uid, case, i, text="Only the patient")
    case["messages"][1]["text"] = "Something new."
    FAIL["code"] = 403
    _refused(case_voice.speak, uid, case, 2, text="has not been used")
    FAIL.clear()
    feats = cost_ledger.summarize_costs(1)["by_feature"]
    assert feats["case_voice_listen"] > 0 and feats["case_voice_speak"] > 0
    case_practice.os.remove(case_practice._path(uid, cid))


def check_access(url, admin, other, uid, other_uid):
    base = url.replace("/webapp/", "")
    mine, theirs, arabic = _case(uid), _case(other_uid), _case(uid, language="Arabic")
    a, o = {"Authorization": f"Bearer {admin}"}, {"Authorization": f"Bearer {other}"}
    with httpx.Client(base_url=base, trust_env=False, timeout=20) as c:
        assert c.get("/api/me", headers=a).json()["voice_cases"] == "on" and c.get("/api/me", headers=o).json()["voice_cases"] is None
        n = len(SPOKEN), len(HEARD)
        for path in (f"/api/cases/{theirs}", f"/api/cases/{mine}"):
            assert c.get(path + "/say/0", headers=o).status_code == 403
            assert c.post(path + "/hear", headers=o, content=_wav()).status_code == 403
        assert c.get(f"/api/cases/{mine}/say/0").status_code == 401
        assert c.get(f"/api/cases/{arabic}/say/0", headers=a).status_code == 400
        assert c.post(f"/api/cases/{mine}/hear", headers=a, content=_wav(60)).status_code == 413
        assert n == (len(SPOKEN), len(HEARD))                                 # none of these reached Google
        r = c.get(f"/api/cases/{mine}/say/0", headers=a)
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
        r = c.post(f"/api/cases/{mine}/hear", headers=a, content=_wav())
        assert r.json()["text"].startswith("Where") and float(r.headers["x-voice-cost"]) > 0
    for u, cid in ((uid, mine), (other_uid, theirs), (uid, arabic)):
        os.remove(case_practice._path(u, cid))


def check_browser(url, token, uid, other_token, other_uid):
    from playwright.sync_api import sync_playwright

    def answer(user_id, case, text, **k):
        role = "finding" if "order" in text else "patient"
        msg = {"role": role, "text": "It goes down my left arm." if role == "patient" else "ECG: ST elevation"}
        case["messages"] += [{"role": "student", "text": text}, msg]
        case_practice.save(user_id, case)
        return {"message": msg, "turns_left": 20}
    case_practice.reply = answer
    pdf = os.path.join(ws._tmp, "b.pdf")
    with open(pdf, "wb") as f:
        f.write(ws._pdf_bytes())

    def open_case(page, u, cid):
        page.goto(url)
        ws._wait_for(page, "typeof me !== 'undefined' && !!me && !document.getElementById('splash')")
        page.evaluate(f"openBook('{books[u]}')")
        ws._wait_for(page, "typeof currentBook !== 'undefined' && !!currentBook")
        page.evaluate(f"api('/api/cases/{cid}').then(renderCase)")
        page.wait_for_selector("#case-input")

    books = {u: library.add_book(u, "Cardiology", pdf, 1) for u in (uid, other_uid)}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=ws._chromium(), args=["--use-fake-device-for-media-stream"])
        ctx, page, errors = ws._new_page(browser)
        ctx.grant_permissions(["microphone"])
        page.set_viewport_size({"width": 390, "height": 844})
        page.add_init_script(f"localStorage.setItem('mtk_web_token', {json.dumps(token)}); window.__played = [];"
                             "HTMLMediaElement.prototype.play = (o => function () { if (this.src.startsWith('blob:')) window.__played.push(this.src);"
                             " return o.call(this); })(HTMLMediaElement.prototype.play);")
        open_case(page, uid, _case(uid, books[uid]))
        page.wait_for_selector("#case-mic")
        page.wait_for_selector(".case-patient .case-say")
        n = len(HEARD)
        page.click("#case-mic")                                               # a tap starts, a tap ends
        page.wait_for_selector("#case-mic.is-on")
        page.wait_for_timeout(1200)
        if SHOTS:
            page.locator("#case-mic").scroll_into_view_if_needed()
            page.screenshot(path=os.path.join(SHOTS, "voice-recording.png"))
        page.click("#case-mic")
        ws._wait_for(page, "document.getElementById('case-input').value === 'Where is the pain? Does it spread?'")
        sound = base64.b64decode(HEARD[-1]["audio"]["content"])
        assert len(HEARD) == n + 1 and 0.8 < len(sound) / 32000 < 4 and any(sound)      # a real recording got there
        assert page.eval_on_selector_all(".case-student", "els => els.length") == 0      # not sent before it's checked
        played = page.evaluate("window.__played.length")
        page.click("#case-send")
        ws._wait_for(page, f"window.__played.length === {played + 1}")
        assert page.eval_on_selector_all(".case-say", "els => els.length") == 2
        assert "Voice cost" in page.inner_text("#case-voice-cost")
        if SHOTS:
            page.locator(".case-voice-ai").scroll_into_view_if_needed()
            page.screenshot(path=os.path.join(SHOTS, "voice-answer.png"))
        page.fill("#case-input", "I order an ECG")                            # a finding: shown, not spoken
        page.click("#case-send")
        page.wait_for_selector(".case-finding")
        page.wait_for_timeout(400)
        assert page.evaluate("window.__played.length") == played + 1 and page.query_selector(".case-finding .case-say") is None
        page.click(".case-say >> nth=1")                                      # hear it again
        ws._wait_for(page, f"window.__played.length === {played + 2}")
        page.uncheck("#case-voice-auto")
        page.fill("#case-input", "And now?")
        page.click("#case-send")
        ws._wait_for(page, "document.querySelectorAll('.case-say').length === 3")
        page.wait_for_timeout(400)
        assert page.evaluate("window.__played.length") == played + 2
        # held down: letting go ends it
        box = page.locator("#case-mic").bounding_box()
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.mouse.down()
        page.wait_for_selector("#case-mic.is-on")
        page.wait_for_timeout(1100)
        page.mouse.up()
        ws._wait_for(page, "document.getElementById('case-input').value.startsWith('Where is')")
        # leaving the case stops the recording and sends nothing
        n = len(HEARD)
        page.click("#case-mic")
        page.wait_for_selector("#case-mic.is-on")
        page.click("#case-back")
        page.wait_for_timeout(700)
        assert len(HEARD) == n and not errors, errors
        ctx.close()
        # the microphone refused
        ctx, page, errors = ws._new_page(browser)
        page.add_init_script(f"localStorage.setItem('mtk_web_token', {json.dumps(token)});"
                             "navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('no', 'NotAllowedError'));")
        open_case(page, uid, _case(uid, books[uid]))
        page.wait_for_selector("#case-mic")
        page.click("#case-mic")
        ws._wait_for(page, "document.getElementById('case-voice-note').textContent.includes('blocked')")
        assert not errors, errors
        ctx.close()
        # a customer: the case as before, no voice script
        ctx, page, errors = ws._new_page(browser)
        page.add_init_script(f"localStorage.setItem('mtk_web_token', {json.dumps(other_token)});")
        open_case(page, other_uid, _case(other_uid, books[other_uid]))
        page.wait_for_timeout(500)
        assert page.query_selector("#case-mic") is None and page.query_selector(".case-voice") is None
        assert page.evaluate("typeof window.CaseVoice") == "undefined" and not errors, errors
        browser.close()


def main():
    stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Google)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    case_voice.LISTEN_URL = f"http://127.0.0.1:{stub.server_port}/listen"
    case_voice.SPEAK_URL = f"http://127.0.0.1:{stub.server_port}/speak"
    for name in ("boss", "cust"):
        accounts.create_account(name, "Pw-12345", "", None, 30, "max")
    accounts._update("boss", lambda a: a.update(telegram_id=999001))
    server, url = ws._serve()
    try:
        admin, other = (accounts.web_login(n, "Pw-12345", "1.1.1.1")[0] for n in ("boss", "cust"))
        uid, other_uid = (accounts.web_session(t)["uid"] for t in (admin, other))
        check_server(uid)
        check_access(url, admin, other, uid, other_uid)
        check_browser(url, admin, uid, other, other_uid)
    finally:
        server.should_exit = True
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
    print("CASE VOICE OK")
