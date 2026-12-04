import html
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen


BASE = "https://analyst-assessment-production.up.railway.app"


def fetch(path):
    with urlopen(BASE + path, timeout=25) as response:
        return response.read().decode()


def clean(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value)).split())


def detail(path):
    page = fetch(path)
    name = clean(re.search(r"<h1>(.*?)</h1>", page, re.S)[1])
    address = re.search(r"<dt>Address</dt>\s*<dd>(.*?)</dd>", page, re.S)[1]

    street, city_line = map(clean, re.split(r"<br\s*/?>", address))
    city, state, zip_code = re.fullmatch(
        r"(.+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)", city_line
    ).groups()

    offerings = re.search(
        r"<dt>Care Offerings</dt>\s*<dd>(.*?)</dd>", page, re.S
    )[1]
    care = [
        clean(value)
        for value in re.findall(r"<span[^>]*>(.*?)</span>", offerings, re.S)
    ]
    if not all((name, street, city, care)):
        raise ValueError(f"Incomplete community detail {path}")

    phone = re.search(r"<dt>Phone</dt>\s*<dd>(.*?)</dd>", page, re.S)
    return {
        "name": name,
        "billing_street": street,
        "billing_city": city,
        "billing_state": state,
        "billing_zip": zip_code,
        "care_type": ", ".join(care),
        "phone": clean(phone[1]) if phone else "",
        "source": BASE + path,
    }


def scrape():
    page = "/communities"
    visited, paths = set(), set()
    expected = None

    while page:
        if page in visited:
            raise ValueError("Repeated communities page")
        visited.add(page)

        body = fetch(page)
        match = re.search(r"Page (\d+) of (\d+) .*? (\d+) communities listed", body)
        if not match:
            raise ValueError("Could not verify directory pagination")

        current, last, total = map(int, match.groups())
        if current != len(visited) or expected not in (None, (last, total)):
            raise ValueError("Directory changed during scraping")
        expected = (last, total)

        links = set(re.findall(r'href="(/communities/[^"]+)"', body))
        if not links or links & paths:
            raise ValueError(f"Missing or repeated community listings at {page}")
        paths.update(links)

        next_page = re.search(
            r'href="(/communities\?page=\d+)"[^>]*>\s*Next\b', body
        )
        page = next_page[1] if next_page else None

    if expected != (len(visited), len(paths)):
        raise ValueError("Incomplete directory roster")

    home = fetch("/")
    paths.update(re.findall(r'href="(/communities/[^"]+)"', home))
    advertised = re.search(r"serve (\d+) communities", home)
    if advertised and int(advertised[1]) != len(paths):
        raise ValueError("Discovered roster differs from homepage count")

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(detail, sorted(paths)))