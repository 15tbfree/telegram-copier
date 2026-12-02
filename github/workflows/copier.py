import os
import re
import time
import json
import html
import requests
from io import BytesIO
from urllib.parse import urljoin
from bs4 import BeautifulSoup, NavigableString, Tag

TOKEN = os.getenv("BOT_TOKEN")
TARGET = os.getenv("TARGET_CHANNEL", "@textmextch")

SOURCES = [
    x.strip().lstrip("@")
    for x in os.getenv("SOURCE_CHANNELS", "").split(",")
    if x.strip()
]

if not TOKEN or not TARGET or not SOURCES:
    raise SystemExit("ERROR: تنظیمات ناقص است.")

BASE = f"https://api.telegram.org/bot{TOKEN}"

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0"})

STATE_FILE = "state.json"


def api(method, data=None, files=None):
    r = S.post(f"{BASE}/{method}", data=data, files=files, timeout=90)
    result = r.json()
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result["result"]


def load_states():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {}


def save_states(states):
    with open(STATE_FILE, "w") as f:
        json.dump(states, f, indent=2)


def convert_node(node, source):
    if isinstance(node, NavigableString):
        text = str(node)
        return text

    if not isinstance(node, Tag):
        return ""

    tag = node.name.lower()

    if tag == "br":
        return "\n"

    content = "".join(convert_node(child, source) for child in node.children)

    if tag == "a":
        href = node.get("href", "")
        if href.startswith(("https://", "http://", "tg://", "t.me/")):
            return f'<a href="{href}">{content}</a>'
        return content

    allowed = {
        "b": "b", "strong": "b",
        "i": "i", "em": "i",
        "u": "u", "ins": "u",
        "s": "s", "strike": "s", "del": "s",
        "code": "code", "pre": "pre",
        "blockquote": "blockquote"
    }

    if tag in allowed:
        return f"<{allowed[tag]}>{content}</{allowed[tag]}>"

    if tag in ("p", "div"):
        return content + "\n"

    return content


def format_text(text):
    soup = BeautifulSoup(text, "html.parser")
    return "".join(convert_node(child, "") for child in soup.contents).strip()


def read_page(source, before=None):
    url = f"https://t.me/s/{source}"
    params = {"before": before} if before else None
    
    response = S.get(url, params=params, timeout=40)
    response.raise_for_status()
    
    soup = BeautifulSoup(response.text, "html.parser")
    posts = []
    
    for item in soup.select(".tgme_widget_message"):
        post_id = item.get("data-post", "")
        try:
            number = int(post_id.rsplit("/", 1)[1])
        except (ValueError, IndexError):
            continue
        
        text_element = item.select_one(".tgme_widget_message_text")
        text = text_element.decode_contents() if text_element else ""
        
        media = []
        
        # عکس
        for element in item.select(".tgme_widget_message_photo_wrap"):
            style = element.get("style", "")
            match = re.search(r"""url $['"]?(.*?)['"]?$""", style)
            if match:
                media.append(("photo", urljoin(url, match.group(1))))
        
        # ویدیو
        for element in item.select("video, video source"):
            src = element.get("src")
            if src:
                media.append(("video", urljoin(url, src)))
        
        # صدا
        for element in item.select("audio, audio source"):
            src = element.get("src")
            if src:
                media.append(("audio", urljoin(url, src)))
        
        # فایل
        for element in item.select(".tgme_widget_message_document_wrap a"):
            href = element.get("href")
            if href:
                media.append(("document", urljoin(url, href)))
        
        # حذف تکراری
        unique = []
        seen = set()
        for kind, link in media:
            if link not in seen:
                unique.append((kind, link))
                seen.add(link)
        
        posts.append({
            "id": number,
            "text": text,
            "media": unique
        })
    
    return posts


def get_new_posts(source, last_id):
    print(f"Checking @{source} ...")
    
    collected = {}
    before = None
    
    for _ in range(100):
        posts = read_page(source, before)
        if not posts:
            break
        
        for post in posts:
            if post["id"] > last_id:
                collected[post["id"]] = post
        
        oldest = min(p["id"] for p in posts)
        if oldest <= last_id:
            break
        if before == oldest:
            break
        before = oldest
    
    return [collected[k] for k in sorted(collected)]


def send_text(text):
    formatted = format_text(text)
    if not formatted:
        return
    
    # تقسیم به chunks
    while formatted:
        chunk = formatted[:3800]
        if len(formatted) > 3800:
            split = chunk.rfind("\n")
            if split > 0:
                chunk = chunk[:split]
        
        api("sendMessage", {
            "chat_id": TARGET,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true"
        })
        
        formatted = formatted[len(chunk):].lstrip("\n")


def send_media(kind, url, caption=None):
    response = S.get(url, timeout=90)
    response.raise_for_status()
    
    content_type = response.headers.get("Content-Type", "").split(";")[0]
    
    field_map = {
        "photo": ("photo", "sendPhoto", "media.jpg"),
        "video": ("video", "sendVideo", "media.mp4"),
        "audio": ("audio", "sendAudio", "media.mp3"),
        "document": ("document", "sendDocument", "file")
    }
    
    field, method, filename = field_map.get(kind, ("document", "sendDocument", "file"))
    
    data = {"chat_id": TARGET}
    if caption:
        data["caption"] = caption
        data["parse_mode"] = "HTML"
    
    if kind == "video":
        data["supports_streaming"] = "true"
    
    api(method, data, {
        field: (filename, BytesIO(response.content), content_type)
    })


def process_post(post):
    number = post["id"]
    print(f"Processing post {number}")
    
    text = post["text"]
    media = post["media"]
    
    if not media and not text:
        print("Empty post, skipped")
        return
    
    # اگه یدونه مدیا داره با کپشن
    if len(media) == 1 and text:
        kind, url = media[0]
        formatted = format_text(text)
        try:
            send_media(kind, url, formatted)
            print(f"Media sent: {kind}")
        except Exception as e:
            print(f"Media error: {e}")
            # fallback به متن
            if formatted:
                send_text(formatted)
    
    # چندتا مدیا
    elif len(media) > 1:
        if text:
            send_text(text)
        for kind, url in media:
            try:
                send_media(kind, url)
                print(f"Media sent: {kind}")
            except Exception as e:
                print(f"Media error: {e}")
            time.sleep(1)
    
    # فقط یدونه مدیا بدون متن
    elif len(media) == 1:
        kind, url = media[0]
        try:
            send_media(kind, url)
            print(f"Media sent: {kind}")
        except Exception as e:
            print(f"Media error: {e}")
    
    # فقط متن
    elif text:
        send_text(text)
        print("Text sent")
    
    print(f"Completed: {number}")


def main():
    print("=" * 50)
    print("TELEGRAM COPIER - GitHub Actions")
    print("=" * 50)
    print(f"Target: {TARGET}")
    print(f"Sources: {SOURCES}")
    print("=" * 50)
    
    states = load_states()
    
    # مقداردهی اولیه
    for source in SOURCES:
        key = source.lower()
        if key not in states:
            posts = read_page(source)
            if posts:
                states[key] = max(p["id"] for p in posts)
                save_states(states)
                print(f"Initialized @{source} at {states[key]}")
    
    # پردازش
    for source in SOURCES:
        key = source.lower()
        last_id = states.get(key)
        if last_id is None:
            continue
        
        try:
            posts = get_new_posts(source, last_id)
            if not posts:
                print(f"No new posts: @{source}")
                continue
            
            print(f"Found {len(posts)} posts in @{source}")
            
            for post in posts:
                process_post(post)
                states[key] = post["id"]
                save_states(states)
                time.sleep(2)
        
        except Exception as e:
            print(f"ERROR @{source}: {e}")
    
    print("Done!")


if __name__ == "__main__":
    main()
