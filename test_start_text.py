"""
/start sells (owner, 20 Dec 2026): someone not paying -- new, on free days, or a guest whose trial is over -- gets what
they get and three things to try, with an "Open app" button; paying users and the admin keep the usual welcome; a
deep-link payload ("/start gift" from the shop's iMD gift message) works like a plain /start; the bot's description
and short description lead with the free trial and are set only when they differ.
Run: python test_start_text.py  (prints "START TEXT OK"), or with pytest.
"""
import asyncio
import os
import shutil
import tempfile
from types import SimpleNamespace

_tmp = tempfile.mkdtemp(prefix="tk-start-")
ADMIN = 999001
os.environ["STORAGE_DIR"] = _tmp
os.environ["ADMIN_USER_IDS"] = str(ADMIN)
os.environ.pop("BOOKS_BUCKET", None)
os.environ["WEBAPP_URL"] = "https://medicaltoolkit.app/webapp/"
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("BACKUP_KEY", Fernet.generate_key().decode())

import bot as bot_module  # noqa: E402
import promos  # noqa: E402
import subscriptions  # noqa: E402
from config import TRIAL_DAYS  # noqa: E402


class FakeBot:
    def __init__(self, desc="", short=""):
        self.sent = []
        self.desc, self.short = desc, short
        self.set_calls = []

    async def send_message(self, chat_id=None, text="", **kw):
        self.sent.append((chat_id, text))

    async def get_my_name(self):
        return SimpleNamespace(name=bot_module.BOT_DISPLAY_NAME)

    async def get_my_description(self):
        return SimpleNamespace(description=self.desc)

    async def get_my_short_description(self):
        return SimpleNamespace(short_description=self.short)

    async def set_my_description(self, description):
        self.set_calls.append("description")
        self.desc = description

    async def set_my_short_description(self, short_description):
        self.set_calls.append("short")
        self.short = short_description


class FakeMessage:
    def __init__(self, uid, text="/start"):
        self.from_user = SimpleNamespace(id=uid, username=f"u{uid}")
        self.text = text
        self.answers = []

    async def answer(self, text, reply_markup=None, **kw):
        self.answers.append((text, reply_markup))
        return SimpleNamespace(delete=self._noop)

    async def answer_animation(self, animation=None, caption="", reply_markup=None, **kw):
        self.answers.append((caption, reply_markup))
        return SimpleNamespace(animation=SimpleNamespace(file_id="anim-1"))

    async def _noop(self):
        return None


def _start(uid, text="/start"):
    fake = FakeBot()
    bot_module.bot = fake
    promos._seen_today.clear()
    msg = FakeMessage(uid, text)
    asyncio.run(bot_module.cmd_start(msg))
    welcome, kb = [a for a in msg.answers if a[0] != "…"][0]
    buttons = [b for row in (kb.inline_keyboard if kb else []) for b in row]
    return welcome, buttons, fake.sent


def test_start_text():
    try:
        # A new person: the free days, three real things to try, an "Open app" Web App button; the trial then starts.
        welcome, buttons, sent = _start(5101)
        assert f"{TRIAL_DAYS} days of Medical Toolkit Basic free" in welcome and "no sign-up" in welcome, welcome
        for thing in ("highlight", "Ask your book", "interactions"):
            assert thing in welcome, (thing, welcome)
        assert buttons and buttons[0].text == "📚 Open app" and buttons[0].web_app is not None
        assert subscriptions.get_status(5101).get("trial", {}).get("started_at")
        assert any("days of Medical Toolkit Basic free" in t for _, t in sent)       # the trial's own message follows

        # The same person again, on their free days: the days left, not "you get".
        welcome, buttons, _ = _start(5101)
        assert "Your free Medical Toolkit Basic is on" in welcome and "left" in welcome, welcome
        assert buttons[0].text == "📚 Open app"

        # A deep link's payload ("/start gift"): the same welcome, nothing breaks.
        welcome, buttons, _ = _start(5102, "/start gift")
        assert f"{TRIAL_DAYS} days of Medical Toolkit Basic free" in welcome
        assert buttons[0].text == "📚 Open app"
        welcome, _, _ = _start(5103, "/start some-other_payload")
        assert "Welcome to Medical Toolkit" in welcome

        # A guest whose trial is over: guest mode and where to buy, no promise of free days.
        promos._mark_trial(5104, {"refused": "test"})
        welcome, buttons, _ = _start(5104)
        assert "Guest mode is free" in welcome and "days of Medical Toolkit Basic free" not in welcome, welcome
        assert "Upload" not in welcome and "calculators" in welcome, welcome     # only what a guest can use
        assert buttons[0].text == "📚 Open app"

        # A paying user and the admin: the usual welcome and button.
        subscriptions.grant_premium(5105, 30, source="admin", tier="basic")
        welcome, buttons, _ = _start(5105)
        assert "Lets Go." in welcome and "free" not in welcome, welcome
        assert buttons[0].text == "📚 Open Medical Toolkit"
        welcome, buttons, _ = _start(ADMIN)
        assert "Lets Go." in welcome
        assert promos.start_text(ADMIN) is None and promos.start_text(5105) is None

        # Short texts (Telegram's limits: 120 and 512 characters), set once and only when they differ.
        assert len(promos.BOT_SHORT_DESCRIPTION) <= 120 and len(promos.BOT_DESCRIPTION) <= 512
        assert "free" in promos.BOT_SHORT_DESCRIPTION and "free" in promos.BOT_DESCRIPTION
        assert len(promos.start_text(5106)) < 600
        fake = FakeBot(desc="Old text", short="Old short")
        bot_module.bot = fake
        asyncio.run(bot_module._sync_bot_profile())
        assert fake.set_calls == ["description", "short"]
        assert fake.desc == promos.BOT_DESCRIPTION and fake.short == promos.BOT_SHORT_DESCRIPTION
        asyncio.run(bot_module._sync_bot_profile())
        assert fake.set_calls == ["description", "short"]                            # unchanged: no second call
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


if __name__ == "__main__":
    test_start_text()
    print("START TEXT OK")
