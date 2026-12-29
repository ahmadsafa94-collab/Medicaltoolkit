"""
The tutorial videos: one in each section of the website's Features page, and posted by the bot to the Toolkit's channel.
Telegram is played here: nothing is sent.
Run: python test_tutorials.py  (prints "TUTORIALS OK").
"""
import asyncio
import os
import re
import tempfile
from types import SimpleNamespace as NS

os.environ["STORAGE_DIR"] = tempfile.mkdtemp()
os.environ["ADMIN_USER_IDS"] = "7"
for k in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(k, "1:test")

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from starlette.testclient import TestClient

import subscriptions
import tutorials
import webapp_api

subscriptions.is_admin = lambda uid: uid == 7
tutorials.PAUSE_SECONDS = 0
HERE = os.path.dirname(os.path.abspath(__file__))


class Bot:
    last = 100

    def __init__(self, fail=None):
        self.videos, self.said, self.pins, self.fail, self.log, self.edits = [], [], [], dict(fail or {}), [], []

    async def set_chat_photo(self, chat, photo):
        self._step("photo")
        assert os.path.getsize(photo.path) > 10_000

    async def set_chat_description(self, chat, text):
        self._step("about")
        assert len(text) <= 255 and "medicaltoolkit.app" in text and "Medicaltoolkit_bot" in text

    def _step(self, name):
        if name in self.fail:
            raise self.fail.pop(name)
        self.log.append(name)

    async def send_video(self, chat, video, caption=None, **kw):
        name = os.path.basename(video.path)[:-4]
        if name in self.fail:
            raise self.fail.pop(name)
        assert os.path.exists(video.path) and os.path.exists(kw["thumbnail"].path) and kw["parse_mode"] is None
        self.log.append(name)
        self.videos.append((chat, name, caption, kw["disable_notification"]))
        Bot.last += 1                      # a channel never uses a number twice
        return NS(message_id=Bot.last)

    async def pin_chat_message(self, chat, mid, **kw):
        self._step("pin")
        self.pins.append((chat, mid))

    id = 55
    rights = None      # the bot's rights in the owner's channel; None: it isn't there

    async def get_chat(self, name):
        assert name == "@medical_toolkit"
        if self.rights is None:
            raise TelegramBadRequest(method=None, message="chat not found")
        return NS(id=-1001, type="channel", title="Medical Toolkit")

    async def get_chat_member(self, chat, user):
        assert (chat, user) == (-1001, 55)
        return NS(status="administrator", can_post_messages=True, can_edit_messages=True, can_change_info=self.rights)

    async def edit_message_text(self, text, chat_id, message_id, **kw):
        self._step("edit")
        self.edits.append((chat_id, message_id, text, [b.url for row in kw["reply_markup"].inline_keyboard for b in row]))

    async def send_message(self, chat, text, **kw):
        if chat < 0:
            self._step("intro")
            assert "{" not in text and text.count("<b>") == text.count("</b>") and "https://medicaltoolkit.app" in text and "@Medicaltoolkit_bot" in text
            return NS(message_id=99)
        self.said.append((chat, text))


def event(user=7, status="administrator", can_post=True, chat=-1001, can_info=True, kind="channel"):
    return NS(chat=NS(id=chat, type=kind, title="Medical Toolkit"), from_user=NS(id=user),
              new_chat_member=NS(status=status, can_post_messages=can_post, can_change_info=can_info, can_edit_messages=True))


async def settle():
    while tutorials._tasks:
        await asyncio.gather(*list(tutorials._tasks))


async def bot_part():
    names = [p[0] for p in tutorials.POSTS]
    # nobody else's channel, no group, not without the right to post
    b = Bot()
    for e in (event(user=8), event(kind="group"), event(status="left"), event(status="member"), event(can_post=False), event(can_info=False)):
        await tutorials.added_to_channel(e, b)
        await settle()
    assert not b.videos and not b.log and "Post messages" in b.said[0][1] and "Change channel info" in b.said[1][1]
    tutorials.resume(b); await settle()
    assert not b.videos

    b.rights = False                    # in the channel, a right missing: it waits
    tutorials.resume(b); await settle()
    assert not b.videos and not b.log

    # already in the channel when it starts: it begins by itself, and tells the admins
    c = Bot(); c.rights = True
    tutorials.resume(c); await settle()
    assert c.log == ["photo", "about", "intro", "pin"] + names + ["edit"] and c.said[-1][0] == 7 and "is ready" in c.said[-1][1]
    os.remove(tutorials._STATE)

    # a lost connection in the middle: it stops, says so, and a second try goes on without repeating
    b = Bot({"photo": TelegramBadRequest(method=None, message="no right"), "quizzes": TelegramNetworkError(method=None, message="lost"), "summaries": TelegramRetryAfter(method=None, message="slow", retry_after=0)})
    await tutorials.added_to_channel(event(), b); await settle()
    assert [v[1] for v in b.videos] == names[:4] and "4 of 12" in b.said[-1][1]
    assert b.log == ["about", "intro", "pin"] + names[:4] and b.pins == [(-1001, 99)]   # the introduction comes first, pinned
    b2 = Bot()
    tutorials.resume(b2); await settle()
    assert [v[1] for v in b2.videos] == names[4:] and "all 12" in b2.said[-1][1]
    assert b2.log == ["photo"] + names[4:] + ["edit"] and "Not done" not in b2.said[-1][1], b2.log   # what failed is tried again, nothing else
    sent = b.videos + b2.videos
    assert all(v[0] == -1001 for v in sent) and [v[3] for v in sent] == [True] * 12
    for i, v in enumerate(sent, 1):
        assert v[2].startswith(f"{i}. ") and v[2].endswith("medicaltoolkit.app") and "@" not in v[2]

    # the pinned message ends up with a link to each video's own post, the price and the three buttons
    [(chat, mid, text, urls)] = b2.edits
    ids = tutorials._load()["sent"]
    links = dict(re.findall(r'<a href="https://t.me/medical_toolkit/(\d+)">([^<]+)</a>', text))
    assert (chat, mid) == (-1001, 99) and set(links) == {str(ids[n]) for n in names} and len(links) == 12
    assert links[str(ids["drug-lookup"])] == "Drug LookUp" and links[str(ids["calculators"])] == "53 clinical calculators"
    assert "starting at $5" in text and "{" not in text and text.count("<") < 100
    assert urls == ["https://medicaltoolkit.app", "https://t.me/Medicaltoolkit_bot?start=channel", "https://t.me/uptodate_admin"]
    # the message posted before it had links is edited once at a start, and not again
    st = tutorials._load(); st.pop("intro_mark"); tutorials._save(st)
    e = Bot(); tutorials.resume(e); await settle(); assert e.log == ["edit"]
    e = Bot(); tutorials.resume(e); await settle(); assert e.log == []

    # a video added to the list later: only that one is posted at the next start, then its link goes in the introduction
    st = tutorials._load(); del st["sent"]["buy-a-plan"]; tutorials._save(st)
    e = Bot(); e.rights = True; tutorials.resume(e); await settle()
    assert e.log == ["buy-a-plan", "edit"] and f'/{tutorials._load()["sent"]["buy-a-plan"]}">Watch how to buy and pay</a>' in e.edits[0][2]

    # nothing twice: a changed right, a restart, another channel
    b3 = Bot()
    await tutorials.added_to_channel(event(), b3); await tutorials.added_to_channel(event(chat=-1002), b3)
    tutorials.resume(b3); await settle()
    assert not b3.videos
    assert "already" in await tutorials.post_all(b3)


asyncio.run(bot_part())

# the website: every category of "How it works" has its page with its video and a picture per step, and every video
# is there and streams (iPhones ask for a part first)
import build_howto
page, files = "", []
for c in build_howto.ALL:
    body = open(os.path.join(HERE, "site", "how", c[0] + ".html"), encoding="utf-8").read()
    [f] = re.findall(r'<a class="vid" href="/site/videos/([\w-]+)\.mp4" aria-label="Watch the video: [^"]+">', body)
    files.append(f)
    page += body
assert len(set(files)) == 13
app = TestClient(webapp_api.app, base_url="https://medicaltoolkit.app")
for f in files + [p[0] for p in tutorials.POSTS]:
    path = os.path.join(HERE, "site", "videos", f + ".mp4")
    assert 500_000 < os.path.getsize(path) < 50 * 1024 * 1024, f     # Telegram's limit for a bot
    r = app.get(f"/site/videos/{f}.mp4", headers={"Range": "bytes=0-1"})
    assert r.status_code == 206 and r.headers["content-type"] == "video/mp4" and len(r.content) == 2, (f, r.status_code)
    assert app.get(f"/site/videos/{f}.jpg").headers["content-type"] == "image/jpeg"
for img in set(re.findall(r'src="(/site/img/[^"]+)"', page)):
    assert app.get(img).status_code == 200, img
# the channel's link: on every page of the website, and in the bot
import glob
import keyboards
import promos
CHANNEL = "https://t.me/medical_toolkit"
for f in glob.glob(os.path.join(HERE, "site", "**", "*.html"), recursive=True):
    if not f.endswith("checkout.html"):
        assert CHANNEL in open(f, encoding="utf-8").read(), f
assert CHANNEL in [b.url for row in keyboards.open_app_kb("https://x.y/").inline_keyboard for b in row]
assert "t.me/medical_toolkit" in promos.BOT_DESCRIPTION and len(promos.BOT_DESCRIPTION) <= 512
assert "t.me/medical_toolkit" in promos.BOT_SHORT_DESCRIPTION and len(promos.BOT_SHORT_DESCRIPTION) <= 120
print("TUTORIALS OK")
