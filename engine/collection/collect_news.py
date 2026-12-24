
"""
World360 News Collector
Collects RSS stories from configured sources.
Groups exact duplicate headlines and preserves source attribution.
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import html
import json
import logging
import re
import sys

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import feedparser
import requests
from dateutil import parser as date_parser


ROOT = Path(__file__).resolve().parents[2]
SOURCE_FILE = ROOT / "config" / "sources.json"
OUTPUT_DIR = ROOT / "data" / "collected"

USER_AGENT = "World360MediaNetwork/0.1"
REQUEST_TIMEOUT = 20


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def valid_url(url):
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def load_sources(edition):
    if not SOURCE_FILE.exists():
        raise FileNotFoundError(
            f"Source configuration not found: {SOURCE_FILE}"
        )

    config = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    sources = config.get(edition)

    if not isinstance(sources, list):
        raise ValueError(f"No valid source list for edition: {edition}")

    return [
        source for source in sources
        if isinstance(source, dict) and source.get("enabled") is True
    ]


def get_publication_date(entry):
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)

        if parsed:
            try:
                value = calendar.timegm(parsed)
                return datetime.fromtimestamp(
                    value, timezone.utc
                ).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass

    for key in ("published", "updated"):
        value = entry.get(key)

        if value:
            try:
                date = date_parser.parse(value)

                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)

                return date.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass

    return None


def clean_summary(value):
    value = re.sub(r"<[^>]*>", " ", value or "")
    value = html.unescape(value)
    return " ".join(value.split())[:1500]


def normalise_title(title):
    return " ".join(
        re.sub(r"[^a-z0-9]+", " ", title.lower()).split()
    )


def collect_edition(edition, max_items=15):
    sources = load_sources(edition)

    stories = []
    by_title = {}
    by_url = {}
    errors = []
    successful_sources = 0

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    collected_at = utc_now()

    for source in sources:
        name = source.get("name", "Unknown source")
        feed_url = source.get("url", "")
        category = source.get("category", "Uncategorised")

        if not valid_url(feed_url):
            errors.append({
                "source": name,
                "error": "Invalid feed URL"
            })
            continue

        try:
            response = session.get(
                feed_url,
                timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()

            feed = feedparser.parse(response.content)
            successful_sources += 1

            if not feed.entries:
                logging.warning("%s returned no entries", name)

            for entry in feed.entries[:max_items]:
                title = (entry.get("title") or "").strip()
                article_url = (entry.get("link") or "").strip()

                if not title or not valid_url(article_url):
                    continue

                title_key = normalise_title(title)
                url_key = article_url.split("#")[0].rstrip("/")

                mention = {
                    "source_name": name,
                    "feed_url": feed_url,
                    "article_url": article_url
                }

                existing = (
                    by_url.get(url_key)
                    or by_title.get(title_key)
                )

                if existing:
                    already_listed = any(
                        item["article_url"] == article_url
                        for item in existing["source_mentions"]
                    )

                    if not already_listed:
                        existing["source_mentions"].append(mention)

                    continue

                story_id = hashlib.sha256(
                    f"{title_key}|{url_key}".encode("utf-8")
                ).hexdigest()[:16]

                story = {
                    "id": story_id,
                    "edition": edition,
                    "title": title,
                    "summary": clean_summary(
                        entry.get("summary", "")
                    ),
                    "category": category,
                    "article_url": article_url,
                    "published_at": get_publication_date(entry),
                    "date_missing": get_publication_date(entry) is None,
                    "collected_at": collected_at,
                    "status": "needs_editorial_review",
                    "source_mentions": [mention]
                }

                stories.append(story)
                by_title[title_key] = story
                by_url[url_key] = story

        except requests.RequestException as exc:
            errors.append({
                "source": name,
                "error": str(exc)
            })
            logging.warning("Could not retrieve %s: %s", name, exc)

        except Exception as exc:
            errors.append({
                "source": name,
                "error": str(exc)
            })
            logging.exception("Error processing %s", name)

    session.close()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    output_file = OUTPUT_DIR / f"{edition}.json"

    result = {
        "edition": edition,
        "collected_at": collected_at,
        "sources_configured": len(sources),
        "sources_retrieved": successful_sources,
        "stories_collected": len(stories),
        "stories": stories,
        "source_errors": errors
    }

    output_file.write_text(
        json.dumps(result, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print(f"Edition: {edition}")
    print(f"Sources retrieved: {successful_sources}/{len(sources)}")
    print(f"Stories collected: {len(stories)}")
    print(f"Saved to: {output_file}")

    if errors:
        print(f"Source errors: {len(errors)}")

    return 0 if successful_sources > 0 else 1


def main():
    parser = argparse.ArgumentParser(
        description="Collect World360 RSS news stories."
    )

    parser.add_argument(
        "--edition",
        default="global",
        help="Edition to collect news for."
    )

    parser.add_argument(
        "--max-items",
        type=int,
        default=15,
        help="Maximum stories to read from each feed."
    )

    args = parser.parse_args()

    if args.max_items < 1 or args.max_items > 100:
        parser.error("--max-items must be between 1 and 100")

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s"
    )

    try:
        return collect_edition(
            args.edition,
            args.max_items
        )
    except Exception as exc:
        logging.error("Collection failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
