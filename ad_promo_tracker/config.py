"""Targets and shared constants.

A *target* is one brand in one market on one ad platform. Google targets are captured
automatically from the Ads Transparency Center (search by the brand's website domain, which
also catches agency-run accounts); Meta targets are filled from screenshots you take of the
Meta Ad Library in your own browser (Meta prohibits automated collection - see README).
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import calendar
import datetime as dt
import re


@dataclass(frozen=True)
class Target:
    name: str          # stable key used in file paths, e.g. "lenskart_in_google"
    brand: str         # "lenskart" | "owndays"
    platform: str      # "google" | "meta"
    region: str        # ISO-3166 alpha-2 country the ads were shown in
    domain: str | None = None         # Google: search by landing-page domain
    advertiser_id: str | None = None  # Google: or pin one advertiser account (AR...)

    def to_dict(self) -> dict:
        return asdict(self)


# Lenskart India is the signal; Owndays' home markets are the comparison. Lenskart's GCC
# accounts are small (~300 / ~200 ads all-time) and Owndays SG is the platform-shared market.
DEFAULT_TARGETS: list[Target] = [
    Target("lenskart_in_google", "lenskart", "google", "IN", domain="lenskart.com"),
    Target("owndays_jp_google", "owndays", "google", "JP", domain="owndays.com"),
    Target("owndays_sg_google", "owndays", "google", "SG", domain="owndays.com"),
    Target("owndays_th_google", "owndays", "google", "TH", domain="owndays.com"),
    Target("owndays_tw_google", "owndays", "google", "TW", domain="owndays.com"),
    Target("lenskart_in_meta", "lenskart", "meta", "IN"),
    Target("owndays_jp_meta", "owndays", "meta", "JP"),
]

TARGETS_BY_NAME = {t.name: t for t in DEFAULT_TARGETS}

# ---------------------------------------------------------------- taxonomy
# Primary class answers the investment question: is this ad selling a deal, the brand/product
# at full price, or a new store? Everything else (eye-test bookings, app installs without an
# offer, hiring) is kept separate so it does not dilute or inflate the promo share.
PRIMARY_CLASSES = ["discount_led", "full_price_brand", "store_launch", "service_or_other"]

# Promotion mechanics, tagged independently of the primary class (a store-opening ad with
# "50% off on opening day" is store_launch AND percent_off).
MECHANICS = [
    "bogo",                 # buy 1 get 1, 2-for-1, second pair free
    "membership",           # paid club giving free frames / extra discounts (Gold, Gold Max, Hustlr Club)
    "percent_off",          # "40% off", "-40%" badges, "up to 60% off"
    "price_cut",            # was/now, flat Rs off, sale, clearance
    "free_item",            # free frame / lenses / gift / free upgrade with purchase
    "coupon_or_cashback",   # coupon codes, bank / wallet / card offers, cashback
    "urgency",              # limited time, ends tonight, last day, festive sale window
    "low_price_point",      # "frames from Rs 499" without discount framing
]
DISCOUNT_MECHANICS = {"bogo", "membership", "percent_off", "price_cut", "free_item", "coupon_or_cashback"}

SUBJECTS = ["eyeglasses", "sunglasses", "contact_lenses", "kids", "eye_test_or_service",
            "store", "app", "brand_or_campaign", "other"]
FORMATS = ["image", "video", "text", "html", "unknown"]

# ---------------------------------------------------------------- months & quarters
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def month_bounds(month: str) -> tuple[str, str]:
    m = MONTH_RE.match(month)
    if not m:
        raise ValueError(f"month must be YYYY-MM, got {month!r}")
    y, mo = int(m.group(1)), int(m.group(2))
    last = calendar.monthrange(y, mo)[1]
    return f"{y:04d}-{mo:02d}-01", f"{y:04d}-{mo:02d}-{last:02d}"


def previous_month(today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    first = today.replace(day=1)
    prev = first - dt.timedelta(days=1)
    return f"{prev.year:04d}-{prev.month:02d}"


def iter_months(start: str, end: str) -> list[str]:
    y, m = map(int, start.split("-"))
    ye, me = map(int, end.split("-"))
    out = []
    while (y, m) <= (ye, me):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def shift_month(month: str, k: int) -> str:
    y, m = map(int, month.split("-"))
    idx = y * 12 + (m - 1) + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def calendar_quarter(month: str) -> str:
    y, m = map(int, month.split("-"))
    return f"{y}Q{(m - 1) // 3 + 1}"


def india_fy_quarter(month: str) -> str:
    """Lenskart reports on the Indian fiscal year (April-March). Oct-Dec 2026 -> 'FY27 Q3'."""
    y, m = map(int, month.split("-"))
    fy = y + 1 if m >= 4 else y
    q = ((m - 4) % 12) // 3 + 1
    return f"FY{fy % 100:02d} Q{q}"
