"""Build a dated RSS feed from the public Allnews category listings."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

BASE = "https://www.allnews.ch"
CATEGORIES = ("news", "corporate")
OUTPUT = Path("feeds/allnews.xml")
TZ = ZoneInfo("Europe/Zurich")
MONTHS = dict(zip("jan feb mar apr may jun jul aug sep oct nov dec".split(), range(1, 13)))
DATE = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})\s*[-–]\s*(\d{1,2}):(\d{2})\b", re.I)


def clean(node):
    return " ".join(node.stripped_strings) if node else ""


def dated_card(anchor, url):
    for node in [anchor, *anchor.parents]:
        if node.name in ("body", "html", "[document]"):
            break
        matches = list(DATE.finditer(clean(node)))
        if len(matches) != 1:
            continue
        links = {canonical(a["href"]) for a in node.find_all("a", href=True)}
        links = {u for u in links if u and "/content/" in u}
        if links != {url}:
            continue
        day, mon, year, hour, minute = matches[0].groups()
        if mon.lower() not in MONTHS:
            continue
        return node, datetime(int(year), MONTHS[mon.lower()], int(day), int(hour), int(minute), tzinfo=TZ)
    return None, None


def canonical(href):
    p = urlsplit(urljoin(BASE, href))
    if p.hostname not in ("allnews.ch", "www.allnews.ch"):
        return None
    return urlunsplit(("https", "www.allnews.ch", p.path.rstrip("/"), "", ""))


def parse_listing(html, category):
    soup = BeautifulSoup(html, "html.parser")
    result = {}
    for anchor in soup.find_all("a", href=True):
        url = canonical(anchor["href"])
        if not url or not urlsplit(url).path.startswith(f"/content/{category}/"):
            continue
        heading = anchor.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        if not heading and anchor.parent.name in ("h2", "h3", "h4", "h5"):
            heading = anchor.parent
        card, published = dated_card(anchor, url)
        if not card:
            continue
        if not heading:
            for h in card.find_all(["h2", "h3", "h4", "h5", "h6"]):
                if any(canonical(a["href"]) == url for a in h.find_all("a", href=True)):
                    heading = h
                    break
        title = clean(heading)
        if not title:
            # Do not silently use a combined title + lead as a headline.
            continue
        desc = ""
        for p in anchor.find_all("p") or card.find_all("p"):
            value = clean(p)
            if value and value != title and not DATE.search(value):
                desc = value
                break
        result[url] = (title, desc, published, category)
    return result


def main():
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 ICTjournal-RSS-Mirror/1.0",
                            "Accept": "text/html,application/xhtml+xml",
                            "Accept-Language": "fr-CH,fr;q=0.9"})
    now = datetime.now(timezone.utc)
    items = {}
    for category in CATEGORIES:
        listing = BASE + "/categories/" + category
        found = {}
        for page in range(2):
            r = session.get(listing, params={"page": page} if page else None, timeout=30)
            r.raise_for_status()
            entries = parse_listing(r.content, category)
            print(f"[INFO] {category} page {page}: {len(entries)} dated entries")
            if page == 0 and not entries:
                raise ValueError(f"{category}: no dated headlines on first page")
            found.update(entries)
        if not found or max(v[2] for v in found.values()) < now - timedelta(days=7):
            raise ValueError(f"{category}: empty or stale listing; existing feed preserved")
        items.update(found)
        print(f"[OK] {category}: {len(found)} unique articles; latest {max(v[2] for v in found.values()).isoformat()}")
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    for tag, value in (("title", "Allnews – News et Corporate"), ("link", BASE),
                       ("description", "Actualités publiques Allnews, News et Corporate"),
                       ("language", "fr-CH"), ("lastBuildDate", format_datetime(now))):
        ET.SubElement(channel, tag).text = value
    for url, (title, desc, published, category) in sorted(items.items(), key=lambda p:p[1][2], reverse=True):
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = title
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid", isPermaLink="true").text = url
        ET.SubElement(item, "pubDate").text = format_datetime(published)
        ET.SubElement(item, "category").text = category
        if desc:
            ET.SubElement(item, "description").text = desc
    OUTPUT.parent.mkdir(exist_ok=True)
    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    temp = OUTPUT.with_suffix(".tmp")
    tree.write(temp, encoding="utf-8", xml_declaration=True)
    ET.parse(temp)
    temp.replace(OUTPUT)
    print(f"[OK] allnews: {len(items)} articles -> {OUTPUT}")


if __name__ == "__main__":
    main()
