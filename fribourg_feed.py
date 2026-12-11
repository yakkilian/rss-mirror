"""Generate a dated RSS feed from the public Fribourg news listing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
import re
import unicodedata
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

BASE = "https://www.fr.ch"
LISTING = BASE + "/actualites"
OFFICIAL = BASE + "/toutes-les-actualites/rss.xml"
OUTPUT = Path("feeds/fribourg.xml")
TZ = ZoneInfo("Europe/Zurich")
HEADERS = {"User-Agent": "Mozilla/5.0 ICTjournal-RSS-Mirror/1.0",
           "Accept-Language": "fr-CH,fr;q=0.9"}
MONTHS = dict(zip("janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre".split(), range(1, 13)))
DATE = re.compile(r"Publié\s+le\s+(\d{1,2})\.(\d{2})\.(\d{4})", re.I)
FULL = re.compile(r"publie\s+le\s+(\d{1,2})\s+([a-z]+)\s+(\d{4})\s*[-–]\s*(\d{1,2})[h:](\d{2})", re.I)


def norm(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c)).lower()


def clean(node):
    return " ".join(node.stripped_strings) if node else ""


def canonical(href):
    p = urlsplit(urljoin(BASE, href))
    if p.hostname not in ("fr.ch", "www.fr.ch"):
        return None
    if not re.search(r"/actualites/[^/]+/?$", p.path):
        return None
    if p.path.startswith(("/de/", "/en/")):
        return None
    return urlunsplit(("https", "www.fr.ch", p.path.rstrip("/"), "", ""))


def get(url, **kwargs):
    r = requests.get(url, headers=HEADERS, timeout=25, **kwargs)
    r.raise_for_status()
    return r


def listing_entries(html):
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    for a in soup.find_all("a", href=True):
        url = canonical(a["href"])
        if not url:
            continue
        for node in [a, *a.parents]:
            if node.name in ("body", "html", "[document]"):
                break
            matches = list(DATE.finditer(clean(node)))
            if len(matches) != 1:
                continue
            links = {canonical(x["href"]) for x in node.find_all("a", href=True)}
            links.discard(None)
            if links and links != {url}:
                continue
            d, m, y = map(int, matches[0].groups())
            heading = node.find(["h2", "h3", "h4", "h5"])
            title = clean(heading)
            desc = next((clean(p) for p in node.find_all("p") if len(clean(p)) > 35 and not DATE.search(clean(p))), "")
            entries[url] = (datetime(y, m, d, tzinfo=TZ), title, desc)
            break
    return entries


def article(entry):
    url, (day, title, desc) = entry
    try:
        soup = BeautifulSoup(get(url).content, "html.parser")
        heading = clean(soup.find("h1"))
        if heading:
            title = heading
        text = norm(clean(soup))
        match = FULL.search(text)
        published = day
        if match:
            d, month, y, h, minute = match.groups()
            if month in MONTHS:
                actual = datetime(int(y), MONTHS[month], int(d), int(h), int(minute), tzinfo=TZ)
                if actual.date() != day.date():
                    raise ValueError(f"date mismatch: {day.date()} / {actual.date()}")
                published = actual
        else:
            for t in soup.find_all("time", datetime=True):
                try:
                    dt = datetime.fromisoformat(t["datetime"].replace("Z", "+00:00"))
                    if dt.tzinfo and dt.astimezone(TZ).date() == day.date():
                        published = dt.astimezone(TZ)
                        break
                except ValueError:
                    pass
        if not desc:
            meta = soup.find("meta", attrs={"name": "description"})
            if meta:
                desc = (meta.get("content") or "").strip()
        if not title:
            raise ValueError("empty title")
        return url, title, desc, published
    except Exception as e:
        print(f"[WARN] article {url}: {e}")
        if title:
            return url, title, desc, day
        return None


def main():
    try:
        root = ET.fromstring(get(OFFICIAL).content)
        dates = []
        for i in root.findall(".//item"):
            try:
                dt = parsedate_to_datetime(i.findtext("pubDate"))
                if dt.tzinfo:
                    dates.append(dt)
            except (ValueError, TypeError):
                pass
        print(f"[DIAG] official RSS: {len(dates)} dated items; newest {max(dates).isoformat() if dates else 'unknown'}")
    except Exception as e:
        print(f"[DIAG] official RSS unavailable: {e}")
    entries = {}
    for page in range(2):
        r = get(LISTING, params={"page": page} if page else None)
        found = listing_entries(r.content)
        print(f"[INFO] listing page {page}: {len(found)} dated URLs")
        if not found:
            raise ValueError(f"no dated URLs on page {page}")
        entries.update(found)
    now = datetime.now(timezone.utc)
    if len(entries) < 10 or max(v[0] for v in entries.values()) < now - timedelta(days=7):
        raise ValueError("listing empty, incomplete or stale; previous feed retained")
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = [i for i in pool.map(article, entries.items()) if i]
    if len(items) != len(entries):
        raise ValueError("some articles lack titles; previous feed retained")
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    for tag, value in (("title", "Etat de Fribourg – Actualités"), ("link", LISTING),
                       ("description", "Actualités publiques du canton de Fribourg"),
                       ("language", "fr-CH"), ("lastBuildDate", format_datetime(now))):
        ET.SubElement(channel, tag).text = value
    for url, title, desc, published in sorted(items, key=lambda i:i[3], reverse=True):
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = title
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid", isPermaLink="true").text = url
        ET.SubElement(item, "pubDate").text = format_datetime(published)
        if desc:
            ET.SubElement(item, "description").text = desc
        print(f"[ITEM] {published.isoformat()} {title}")
    OUTPUT.parent.mkdir(exist_ok=True)
    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    temp = OUTPUT.with_suffix(".tmp")
    tree.write(temp, encoding="utf-8", xml_declaration=True)
    ET.parse(temp)
    temp.replace(OUTPUT)
    print(f"[OK] fribourg: {len(items)} articles")


if __name__ == "__main__":
    main()
