from __future__ import annotations

import json
import os
import re
import time as time_mod
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .availability_service import (
    ACTIVE_HOLD_STATES,
    SLOT_STEP,
    _overlaps,
    expire_due_reservations,
    get_or_create_settings,
)
from .models import ReservationModel, VenueAvailabilitySettingsModel, VenueModel
from .promotions_service import get_active_public_promotions_by_venue
from .schemas import (
    PublicPromotionOut,
    RecommendationAvailabilitySnapshotOut,
    RecommendationF3FallbackOut,
    RecommendationItemOut,
    RecommendationOptionsOut,
    RecommendationParsedIntentOut,
    RecommendationRequestIn,
    RecommendationResponseOut,
    RecommendationScoreBreakdownOut,
    SlotAvailabilityItemOut,
    VenueAvailabilityOut,
    VenueSummaryOut,
)

VN_TZ = timezone(timedelta(hours=7))

DISTRICT_CANONICAL: dict[str, tuple[str, str]] = {
    "quận 1": ("district_1", "Quận 1"),
    "quan 1": ("district_1", "Quận 1"),
    "q1": ("district_1", "Quận 1"),
    "q.1": ("district_1", "Quận 1"),
    "district 1": ("district_1", "Quận 1"),
    "quận 3": ("district_3", "Quận 3"),
    "quan 3": ("district_3", "Quận 3"),
    "q3": ("district_3", "Quận 3"),
    "q.3": ("district_3", "Quận 3"),
    "district 3": ("district_3", "Quận 3"),
    "quận 5": ("district_5", "Quận 5"),
    "quan 5": ("district_5", "Quận 5"),
    "q5": ("district_5", "Quận 5"),
    "district 5": ("district_5", "Quận 5"),
    "quận 7": ("district_7", "Quận 7"),
    "quan 7": ("district_7", "Quận 7"),
    "q7": ("district_7", "Quận 7"),
    "q.7": ("district_7", "Quận 7"),
    "district 7": ("district_7", "Quận 7"),
    "bình thạnh": ("binh_thanh", "Bình Thạnh"),
    "binh thanh": ("binh_thanh", "Bình Thạnh"),
    "phú nhuận": ("phu_nhuan", "Phú Nhuận"),
    "phu nhuan": ("phu_nhuan", "Phú Nhuận"),
    "thủ đức": ("thu_duc", "Thủ Đức"),
    "thu duc": ("thu_duc", "Thủ Đức"),
    "thảo điền": ("thu_duc", "Thủ Đức"),
    "tân bình": ("tan_binh", "Tân Bình"),
    "tan binh": ("tan_binh", "Tân Bình"),
}

CUISINE_ALIASES: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "vietnamese",
        "Ẩm thực Việt",
        ("ẩm thực việt", "món việt", "vietnamese", "traditional", "cơm quê", "street food"),
    ),
    (
        "japanese",
        "Nhật Bản",
        ("nhật bản", "món nhật", "japanese", "sushi", "sashimi", "izakaya", "yakiniku", "omakase"),
    ),
    (
        "hotpot_bbq",
        "Lẩu & Nướng",
        ("lẩu & nướng", "lẩu", "nướng", "hotpot", "bbq", "yakiniku"),
    ),
    ("seafood", "Hải sản", ("hải sản", "seafood", "tôm", "cua", "hàu")),
    (
        "vegetarian",
        "Ẩm thực Chay",
        ("ẩm thực chay", "món chay", "chay", "vegetarian", "vegan", "thuần chay"),
    ),
    ("european_fusion", "Ẩm thực Âu", ("ẩm thực âu", "món âu", "european", "fusion", "steak")),
    ("dimsum_chinese", "Dimsum & Hoa", ("dimsum", "món hoa", "trung hoa", "chinese")),
]

AMENITY_ALIASES: list[tuple[str, str, tuple[str, ...]]] = [
    ("private_room", "Phòng riêng", ("phòng riêng", "phòng vip", "private room", "vip")),
    ("parking", "Chỗ đậu ô tô", ("chỗ đậu ô tô", "bãi đỗ xe", "đậu xe", "parking")),
    ("kid_friendly", "Ghế trẻ em", ("ghế trẻ em", "khu trẻ em", "trẻ em", "kid friendly")),
    (
        "outdoor",
        "Bàn ngoài trời",
        ("bàn ngoài trời", "ngoài trời", "sân vườn", "rooftop", "gần sông", "outdoor seating"),
    ),
    ("projector", "Có máy chiếu", ("máy chiếu", "màn hình", "projector")),
    ("wifi", "Wi-Fi miễn phí", ("wi-fi", "wifi")),
    ("wheelchair", "Tiếp cận xe lăn", ("xe lăn", "wheelchair")),
]

OCCASION_PROFILES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "gia đình": ("Gia đình", ("kid_friendly", "private_room", "parking"), ("gia đình", "trẻ em", "sum họp")),
    "family": ("Gia đình", ("kid_friendly", "private_room", "parking"), ("gia đình", "family")),
    "sinh nhật": ("Sinh nhật", ("private_room", "projector", "outdoor"), ("sinh nhật", "tiệc", "kỷ niệm")),
    "birthday": ("Sinh nhật", ("private_room", "projector", "outdoor"), ("sinh nhật", "birthday", "party")),
    "đặt tiệc": ("Đặt tiệc", ("private_room", "projector", "parking"), ("tiệc", "liên hoan", "họp mặt")),
    "party": ("Đặt tiệc", ("private_room", "projector", "parking"), ("tiệc", "party", "group")),
    "hẹn hò": ("Hẹn hò", ("outdoor", "private_room"), ("hẹn hò", "lãng mạn", "ấm cúng", "riêng tư", "date")),
    "date": ("Hẹn hò", ("outdoor", "private_room"), ("hẹn hò", "romantic", "date")),
    "tiếp khách": ("Tiếp khách", ("private_room", "parking", "projector"), ("tiếp khách", "đối tác", "sang trọng")),
    "business": ("Tiếp khách", ("private_room", "parking", "projector"), ("tiếp khách", "business")),
}

STOPWORDS = {
    "tôi", "mình", "muốn", "tìm", "nhà", "hàng", "quán", "ăn", "đi", "cho",
    "người", "khách", "ở", "tại", "khu", "vực", "tầm", "khoảng", "giá", "dưới",
    "trên", "đến", "với", "có", "cần", "và", "hoặc", "tối", "trưa", "sáng",
    "chiều", "nay", "mai", "ngày", "lúc", "giờ", "bữa", "một", "gợi", "ý",
}


@dataclass
class _EvaluatedCandidate:
    venue: VenueModel
    availability: VenueAvailabilityOut
    recommended_slot: SlotAvailabilityItemOut
    available_times: list[str]
    slot_discount: int
    district_score: float
    cuisine_score: float
    budget_score: float
    occasion_amenity_dish_score: float
    quality_slot_score: float
    total_score: float
    matched_attributes: list[str]
    matched_dishes: list[str]
    match_flags: dict[str, bool]


def _api_error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    detail: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": uuid4().hex[:12],
        **extra,
    }
    return HTTPException(status_code=status_code, detail=detail)


def _now_vn() -> datetime:
    return datetime.now(VN_TZ)


def _canonical_district(value: str | None) -> tuple[str | None, str | None]:
    if not value:
        return None, None
    low = value.strip().casefold()
    if low in ("", "all", "tat-ca", "tất cả khu vực", "tất cả"):
        return None, None
    for needle, mapped in DISTRICT_CANONICAL.items():
        if needle in low:
            return mapped
    return low, value.strip()


def _canonical_cuisines(value: str | None) -> tuple[set[str], str | None]:
    if not value:
        return set(), None
    low = value.strip().casefold()
    if low in ("", "all", "tat-ca", "tất cả"):
        return set(), None
    keys: set[str] = set()
    label: str | None = None
    for key, display, terms in CUISINE_ALIASES:
        if any(term in low for term in terms):
            keys.add(key)
            if label is None:
                label = display
    if not keys:
        keys.add(low)
        label = value.strip()
    return keys, label


def _canonical_amenity(value: str) -> tuple[str, str]:
    low = value.strip().casefold()
    for key, display, terms in AMENITY_ALIASES:
        if any(term in low for term in terms):
            return key, display
    return low, value.strip()


def _venue_amenity_keys(venue: VenueModel) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in venue.amenities or []:
        key, _ = _canonical_amenity(str(item))
        found[key] = str(item)
    return found


def _extract_budget_vnd(text: str) -> tuple[int | None, int | None]:
    low = text.casefold()
    range_match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|tr|triệu)?\s*(?:-|–|đến|tới)\s*(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|tr|triệu)",
        low,
    )
    if range_match:
        lo = _scale_vnd(range_match.group(1), range_match.group(2) or range_match.group(4))
        hi = _scale_vnd(range_match.group(3), range_match.group(4))
        return min(lo, hi), max(lo, hi)

    under_match = re.search(
        r"(?:dưới|tối đa|<=|không quá)\s*(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|tr|triệu)",
        low,
    )
    if under_match:
        return None, _scale_vnd(under_match.group(1), under_match.group(2))

    over_match = re.search(
        r"(?:trên|tối thiểu|>=|ít nhất)\s*(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|tr|triệu)",
        low,
    )
    if over_match:
        return _scale_vnd(over_match.group(1), over_match.group(2)), None

    approx_match = re.search(
        r"(?:tầm|khoảng|ngân sách)?\s*(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|tr|triệu)",
        low,
    )
    if approx_match:
        center = _scale_vnd(approx_match.group(1), approx_match.group(2))
        return int(center * 0.7), int(center * 1.3)
    return None, None


def _scale_vnd(raw_num: str, unit: str | None) -> int:
    val = float(raw_num.replace(",", "."))
    u = (unit or "").casefold()
    if u in ("k", "nghìn", "ngàn"):
        return int(val * 1_000)
    if u in ("tr", "triệu"):
        return int(val * 1_000_000)
    return int(val)


def _extract_time_from_text(text: str) -> str | None:
    low = text.casefold()
    hhmm = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if hhmm:
        return f"{int(hhmm.group(1)):02d}:{hhmm.group(2)}"

    h_match = re.search(r"\b([01]?\d|2[0-3])\s*(?:h|giờ)\s*([0-5]\d)?\s*(tối|chiều|sáng|trưa)?", low)
    if h_match:
        hour = int(h_match.group(1))
        minute = int(h_match.group(2) or 0)
        period = h_match.group(3)
        if (
            (period in ("tối", "chiều") and hour < 12)
            or (period == "trưa" and hour < 11)
            or (period is None and hour <= 10 and "tối" in low)
        ):
            hour += 12
        if 0 <= hour <= 23:
            return f"{hour:02d}:{minute:02d}"

    if "trưa" in low:
        return "12:00"
    if "tối" in low:
        return "19:00"
    return None


def _parse_intent(payload: RecommendationRequestIn) -> RecommendationParsedIntentOut:
    now_vn = _now_vn()
    today_vn = now_vn.date()
    nq = payload.natural_query or ""
    nq_low = nq.casefold()

    party_size = payload.party_size
    if party_size is None and nq:
        m_party = re.search(r"(?:nhóm|bàn|cho)?\s*(\d{1,2})\s*(?:người|khách|pax)\b", nq_low)
        if m_party:
            parsed_n = int(m_party.group(1))
            if 1 <= parsed_n <= 50:
                party_size = parsed_n
    if party_size is None:
        party_size = 2

    reserved_date = payload.reserved_date
    if reserved_date is None:
        if "ngày mai" in nq_low or re.search(r"\bmai\b", nq_low):
            reserved_date = (today_vn + timedelta(days=1)).isoformat()
        elif "cuối tuần" in nq_low:
            days_ahead = (5 - today_vn.weekday()) % 7
            if days_ahead == 0 and now_vn.hour >= 21:
                days_ahead = 1
            reserved_date = (today_vn + timedelta(days=days_ahead)).isoformat()
        else:
            reserved_date = today_vn.isoformat()

    reserved_time = payload.reserved_time or (_extract_time_from_text(nq) if nq else None)
    if payload.reserved_date is None and reserved_time is not None and reserved_date == today_vn.isoformat():
        parsed_t = time.fromisoformat(reserved_time)
        if datetime.combine(today_vn, parsed_t, tzinfo=VN_TZ) <= now_vn:
            reserved_date = (today_vn + timedelta(days=1)).isoformat()

    _, district_label = _canonical_district(payload.district)
    if district_label is None and nq:
        _, district_label = _canonical_district(nq)

    _, cuisine_label = _canonical_cuisines(payload.cuisine)
    if cuisine_label is None and nq:
        _, cuisine_label = _canonical_cuisines(nq)

    min_budget = payload.min_budget_vnd
    max_budget = payload.max_budget_vnd
    if min_budget is None and max_budget is None and nq:
        min_budget, max_budget = _extract_budget_vnd(nq)

    occasion_label: str | None = payload.occasion
    if occasion_label is None and nq:
        for key, (display, _, triggers) in OCCASION_PROFILES.items():
            if key in nq_low or any(tr in nq_low for tr in triggers):
                occasion_label = display
                break

    amenities_labels: list[str] = []
    seen_am: set[str] = set()
    for raw_am in payload.amenities:
        key, display = _canonical_amenity(raw_am)
        if key not in seen_am:
            seen_am.add(key)
            amenities_labels.append(display)
    if nq:
        for key, display, terms in AMENITY_ALIASES:
            if key not in seen_am and any(t in nq_low for t in terms):
                seen_am.add(key)
                amenities_labels.append(display)

    mandatory_labels: list[str] = []
    seen_mand: set[str] = set()
    for raw_m in payload.mandatory_amenities:
        key, display = _canonical_amenity(raw_m)
        if key not in seen_mand:
            seen_mand.add(key)
            mandatory_labels.append(display)

    dish_keywords: list[str] = []
    if nq:
        residual = nq_low
        for phrase_group in (
            tuple(DISTRICT_CANONICAL.keys()),
            tuple(t for _, _, terms in CUISINE_ALIASES for t in terms),
            tuple(t for _, _, terms in AMENITY_ALIASES for t in terms),
            tuple(OCCASION_PROFILES.keys()),
            tuple(tr for _, _, trs in OCCASION_PROFILES.values() for tr in trs),
        ):
            for phrase in sorted(phrase_group, key=len, reverse=True):
                residual = residual.replace(phrase, " ")
        residual = re.sub(
            r"\b(?:hôm nay|ngày mai|cuối tuần|\d+(?:[.,]\d+)?\s*(?:k|nghìn|ngàn|tr|triệu|h|giờ)\s*\d*|\d{1,2}:\d{2})\b",
            " ",
            residual,
        )
        cleaned_tokens = re.findall(r"[0-9a-zA-ZÀ-ỹ]+", residual)
        for tok in cleaned_tokens:
            if (
                len(tok) >= 3
                and tok not in STOPWORDS
                and not tok.isdigit()
                and tok not in dish_keywords
            ):
                dish_keywords.append(tok)

    return RecommendationParsedIntentOut(
        party_size=party_size,
        reserved_date=reserved_date,
        reserved_time=reserved_time,
        district=district_label,
        cuisine=cuisine_label,
        min_budget_vnd=min_budget,
        max_budget_vnd=max_budget,
        occasion=occasion_label,
        amenities=amenities_labels,
        mandatory_amenities=mandatory_labels,
        dish_keywords=dish_keywords[:8],
    )


def _validate_intent(intent: RecommendationParsedIntentOut) -> None:
    now_vn = _now_vn()
    try:
        target_date = date.fromisoformat(intent.reserved_date)
    except ValueError as exc:
        raise _api_error(422, "INVALID_DATE", "Ngày đặt bàn phải theo định dạng YYYY-MM-DD.") from exc
    if target_date < now_vn.date():
        raise _api_error(422, "PAST_DATE", "Vui lòng chọn ngày ở hiện tại hoặc tương lai.")
    if intent.reserved_time is not None:
        try:
            target_time = time.fromisoformat(intent.reserved_time)
        except ValueError as exc:
            raise _api_error(422, "INVALID_TIME", "Giờ đặt bàn phải theo định dạng HH:MM.") from exc
        if datetime.combine(target_date, target_time, tzinfo=VN_TZ) <= now_vn:
            raise _api_error(422, "PAST_DATETIME", "Thời gian mong muốn đã qua, vui lòng chọn khung giờ tương lai.")
    if (
        intent.min_budget_vnd is not None
        and intent.max_budget_vnd is not None
        and intent.min_budget_vnd > intent.max_budget_vnd
    ):
        raise _api_error(
            422,
            "INVALID_BUDGET_RANGE",
            "Ngân sách tối thiểu không được lớn hơn ngân sách tối đa.",
        )


def _align_slot_key(reserved_time: str) -> str:
    t = time.fromisoformat(reserved_time)
    minute = 0 if t.minute < 30 else 30
    return f"{t.hour:02d}:{minute:02d}"


def _pick_slot(
    availability: VenueAvailabilityOut,
    reserved_time: str | None,
) -> tuple[SlotAvailabilityItemOut | None, list[str]]:
    open_slots = [s for s in availability.slots if s.status == "available" and not s.is_blocked]
    open_times = [s.time for s in open_slots]
    if not open_slots:
        return None, []
    if reserved_time is not None:
        aligned = _align_slot_key(reserved_time)
        exact = next((s for s in open_slots if s.time == aligned), None)
        return exact, open_times
    for preferred in ("19:00", "18:30", "19:30", "12:00", "18:00"):
        match = next((s for s in open_slots if s.time == preferred), None)
        if match is not None:
            return match, open_times
    return open_slots[0], open_times


def _slot_discount(venue: VenueModel, slot: SlotAvailabilityItemOut) -> int:
    if slot.discount_percent > 0:
        return slot.discount_percent
    for raw in venue.available_slots or []:
        if str(raw.get("time", "")).strip() == slot.time:
            return int(raw.get("discount_percent") or 0)
    return 0


def _score_candidate(
    venue: VenueModel,
    availability: VenueAvailabilityOut,
    slot: SlotAvailabilityItemOut,
    open_times: list[str],
    intent: RecommendationParsedIntentOut,
) -> _EvaluatedCandidate:
    matched_attrs: list[str] = []
    flags: dict[str, bool] = {
        "district": True,
        "cuisine": True,
        "budget": True,
        "amenity_occasion": True,
        "query": True,
    }

    # 1. District (25 pts)
    req_dist_key, req_dist_label = _canonical_district(intent.district)
    venue_dist_key, _ = _canonical_district(venue.district)
    if req_dist_key is None:
        district_score = 15.0
    elif req_dist_key == venue_dist_key:
        district_score = 25.0
        matched_attrs.append(f"Khu vực {req_dist_label or venue.district}")
    else:
        district_score = 0.0
        flags["district"] = False

    # 2. Cuisine (25 pts)
    req_cuisine_keys, _ = _canonical_cuisines(intent.cuisine)
    venue_cuisine_keys, _ = _canonical_cuisines(venue.cuisine)
    if not req_cuisine_keys:
        cuisine_score = 15.0
    elif req_cuisine_keys & venue_cuisine_keys:
        cuisine_score = 25.0
        matched_attrs.append(f"Ẩm thực {venue.cuisine}")
    else:
        cuisine_score = 0.0
        flags["cuisine"] = False

    # 3. Budget overlap (20 pts)
    if intent.min_budget_vnd is None and intent.max_budget_vnd is None:
        budget_score = 12.0
    else:
        req_min = intent.min_budget_vnd if intent.min_budget_vnd is not None else 0
        req_max = intent.max_budget_vnd if intent.max_budget_vnd is not None else 10_000_000
        if venue.max_budget_vnd >= req_min and venue.min_budget_vnd <= req_max:
            budget_score = 20.0
            matched_attrs.append(f"Ngân sách {venue.price_range}")
        elif venue.max_budget_vnd >= int(req_min * 0.8) and venue.min_budget_vnd <= int(req_max * 1.25):
            budget_score = 10.0
            flags["budget"] = False
        else:
            budget_score = 0.0
            flags["budget"] = False

    # 4. Occasion, amenities & F4 dishes / natural query (20 pts)
    venue_amenities = _venue_amenity_keys(venue)
    active_dishes = [
        d for d in (venue.dishes or []) if getattr(d, "deleted_at", None) is None and d.is_available
    ]
    venue_blob = " ".join(
        [
            venue.name,
            venue.tagline,
            venue.description,
            venue.cuisine,
            " ".join(venue.amenities or []),
        ]
    ).casefold()

    desired_am_keys: list[tuple[str, str]] = []
    for am in intent.amenities + intent.mandatory_amenities:
        k, lbl = _canonical_amenity(am)
        if all(existing_k != k for existing_k, _ in desired_am_keys):
            desired_am_keys.append((k, lbl))

    occ_score = 0.0
    if intent.occasion:
        occ_profile = OCCASION_PROFILES.get(intent.occasion.casefold())
        occ_matched = False
        if occ_profile:
            occ_display, occ_ams, occ_terms = occ_profile
            if any(k in venue_amenities for k in occ_ams) or any(t in venue_blob for t in occ_terms):
                occ_score += 8.0
                occ_matched = True
                matched_attrs.append(f"Phù hợp dịp {occ_display}")
        elif intent.occasion.casefold() in venue_blob:
            occ_score += 8.0
            occ_matched = True
            matched_attrs.append(f"Phù hợp {intent.occasion}")
        if not occ_matched:
            flags["amenity_occasion"] = False
    else:
        occ_score += 4.0

    if desired_am_keys:
        am_hits = [(k, lbl) for k, lbl in desired_am_keys if k in venue_amenities]
        occ_score += 7.0 * (len(am_hits) / len(desired_am_keys))
        for k, _ in am_hits:
            matched_attrs.append(venue_amenities[k])
        if len(am_hits) < len(desired_am_keys):
            flags["amenity_occasion"] = False
    else:
        occ_score += 4.0

    matched_dishes: list[str] = []
    if intent.dish_keywords:
        dish_hits = 0
        for dish in active_dishes:
            dish_text = " ".join(
                [dish.name, dish.description, dish.category_name, " ".join(dish.dietary_tags or [])]
            ).casefold()
            if any(kw in dish_text for kw in intent.dish_keywords):
                matched_dishes.append(dish.name)
        text_hits = sum(1 for kw in intent.dish_keywords if kw in venue_blob)
        if matched_dishes or text_hits > 0:
            dish_hits = min(1, len(matched_dishes) + text_hits)
            occ_score += 5.0 * dish_hits
            if matched_dishes:
                matched_attrs.append(f"Có món {', '.join(matched_dishes[:2])}")
        else:
            flags["query"] = False
    else:
        occ_score += 3.0

    occ_score = round(min(20.0, occ_score), 1)

    # 5. Verified quality & slot discount (10 pts)
    discount = _slot_discount(venue, slot)
    quality_score = round(min(8.0, (float(venue.rating or 4.5) / 5.0) * 8.0) + (2.0 if discount > 0 else 0.0), 1)
    if discount > 0:
        matched_attrs.append(f"Ưu đãi {discount}% lúc {slot.time}")

    total_score = round(district_score + cuisine_score + budget_score + occ_score + quality_score, 1)
    return _EvaluatedCandidate(
        venue=venue,
        availability=availability,
        recommended_slot=slot,
        available_times=open_times,
        slot_discount=discount,
        district_score=round(district_score, 1),
        cuisine_score=round(cuisine_score, 1),
        budget_score=round(budget_score, 1),
        occasion_amenity_dish_score=occ_score,
        quality_slot_score=quality_score,
        total_score=total_score,
        matched_attributes=matched_attrs,
        matched_dishes=matched_dishes[:3],
        match_flags=flags,
    )


def _deterministic_explanation(candidate: _EvaluatedCandidate, party_size: int) -> str:
    v = candidate.venue
    parts: list[str] = []
    if candidate.matched_attributes:
        parts.append(", ".join(candidate.matched_attributes[:3]))
    else:
        parts.append(f"{v.cuisine} tại {v.district}, mức giá {v.price_range}")
    slot_info = (
        f"Hiện còn {candidate.recommended_slot.remaining_capacity} chỗ trống lúc "
        f"{candidate.recommended_slot.time} cho {party_size} khách (đánh giá {v.rating:.1f}★)."
    )
    return f"{v.name} phù hợp nhờ {parts[0].lower()}. {slot_info}"


def _build_factual_badges(candidate: _EvaluatedCandidate) -> list[str]:
    v = candidate.venue
    badges = [
        "Đã duyệt",
        v.district,
        v.cuisine,
        v.price_range,
        f"Còn {candidate.recommended_slot.remaining_capacity} chỗ lúc {candidate.recommended_slot.time}",
    ]
    if candidate.slot_discount > 0:
        badges.append(f"Giảm {candidate.slot_discount}% khung giờ")
    return badges[:6]


def _allowed_numbers_for_candidate(candidate: _EvaluatedCandidate, party_size: int) -> set[str]:
    v = candidate.venue
    nums = {
        str(party_size),
        str(v.max_capacity),
        str(v.min_budget_vnd),
        str(v.max_budget_vnd),
        str(v.min_budget_vnd // 1000),
        str(v.max_budget_vnd // 1000),
        str(v.review_count),
        str(candidate.recommended_slot.remaining_capacity),
        str(candidate.recommended_slot.total_capacity),
        str(candidate.slot_discount),
        f"{v.rating:.1f}",
        str(int(v.rating)),
        "1",
        "2",
    }
    for t_str in (candidate.recommended_slot.time, *candidate.available_times):
        for seg in t_str.split(":"):
            nums.add(seg)
            nums.add(str(int(seg)))
    for text in (v.price_range, v.address, v.district, " ".join(v.amenities or [])):
        for m in re.findall(r"\d+(?:[.,]\d+)?", text or ""):
            nums.add(m.replace(",", "."))
            nums.add(m.replace(".", ""))
    return nums


def _is_grounded_explanation(text: str, candidate: _EvaluatedCandidate, party_size: int) -> bool:
    clean = " ".join(text.strip().split())
    if not clean or len(clean) > 340 or "<" in clean or ">" in clean:
        return False
    allowed = _allowed_numbers_for_candidate(candidate, party_size)
    for num in re.findall(r"\d+(?:[.,]\d+)?", clean):
        norm = num.replace(",", ".").replace(".", "") if num.count(".") > 1 else num.replace(",", ".")
        if num not in allowed and norm not in allowed and num.lstrip("0") not in allowed:
            return False
    return True


def _call_llm_provider(
    candidates: list[_EvaluatedCandidate],
    intent: RecommendationParsedIntentOut,
) -> dict[str, str]:
    provider = os.getenv("F9_LLM_PROVIDER", "").strip().lower() or "gemini"
    api_key = (
        os.getenv("F9_LLM_API_KEY", "").strip()
        or os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("OPENAI_API_KEY", "").strip()
    )
    if not api_key:
        raise RuntimeError("LLM_API_KEY_MISSING")

    timeout_sec = float(os.getenv("F9_LLM_TIMEOUT_SECONDS", "").strip() or "2.0")
    model = (
        os.getenv("F9_LLM_MODEL", "").strip()
        or ("gemini-3.5-flash-lite" if provider == "gemini" else "gpt-4o-mini")
    )
    facts = [
        {
            "id": c.venue.id,
            "name": c.venue.name,
            "district": c.venue.district,
            "cuisine": c.venue.cuisine,
            "price_range": c.venue.price_range,
            "rating": c.venue.rating,
            "slot": c.recommended_slot.time,
            "remaining_capacity": c.recommended_slot.remaining_capacity,
            "matched_attributes": c.matched_attributes,
            "matched_dishes": c.matched_dishes,
        }
        for c in candidates
    ]
    prompt = (
        "Bạn là trợ lý DineVina. Hãy viết đúng 1-2 câu tiếng Việt giải thích vì sao mỗi nhà hàng phù hợp. "
        "CHỈ được dùng số liệu và thuộc tính có trong JSON dưới đây, tuyệt đối không bịa thêm món, giá hay tiện ích. "
        "Trả về JSON hợp lệ dạng {\"explanations\": {\"<id>\": \"<1-2 câu>\"}}.\n"
        f"Nhu cầu: party_size={intent.party_size}, date={intent.reserved_date}, time={intent.reserved_time}, "
        f"district={intent.district}, cuisine={intent.cuisine}, occasion={intent.occasion}.\n"
        f"Dữ liệu nhà hàng: {json.dumps(facts, ensure_ascii=False)}"
    )

    if provider == "gemini":
        base_url = (
            os.getenv("F9_LLM_BASE_URL", "").strip().rstrip("/")
            or "https://generativelanguage.googleapis.com/v1beta"
        )
        url = f"{base_url}/models/{model}:generateContent"
        body = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text_out = raw["candidates"][0]["content"]["parts"][0]["text"]
    else:
        base_url = (
            os.getenv("F9_LLM_BASE_URL", "").strip().rstrip("/")
            or "https://api.openai.com/v1"
        )
        url = f"{base_url}/chat/completions"
        body = json.dumps(
            {
                "model": model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text_out = raw["choices"][0]["message"]["content"]

    parsed = json.loads(text_out)
    explanations = parsed.get("explanations", {})
    if not isinstance(explanations, dict):
        raise TypeError("INVALID_LLM_JSON")
    return {str(k): str(v) for k, v in explanations.items()}


def _build_venue_summary_out(
    venue: VenueModel,
    active_promotions: list[PublicPromotionOut] | None = None,
) -> VenueSummaryOut:
    dishes_list = [d for d in (venue.dishes or []) if getattr(d, "deleted_at", None) is None]
    sig = [str(d.name) for d in dishes_list if d.is_signature and d.is_available]
    if not sig:
        sig = [str(d.name) for d in dishes_list if d.is_available][:3]
    base = VenueSummaryOut.model_validate(venue)
    return base.model_copy(
        update={
            "amenities": list(base.amenities or []),
            "signature_dishes_preview": sig[:4],
            "active_promotions": list(active_promotions or []),
        }
    )


def get_recommendation_options(db: Session) -> RecommendationOptionsOut:
    approved = db.query(VenueModel).filter(VenueModel.status == "approved").all()
    if not approved:
        return RecommendationOptionsOut(
            districts=[],
            cuisines=[],
            amenities=[],
            occasions=["Gia đình", "Sinh nhật", "Hẹn hò", "Tiếp khách", "Đặt tiệc"],
            min_budget_vnd=0,
            max_budget_vnd=0,
            max_capacity=0,
            total_approved_venues=0,
        )
    districts: dict[str, str] = {}
    cuisines: dict[str, str] = {}
    amenities: dict[str, str] = {}
    for v in approved:
        dk, dl = _canonical_district(v.district)
        if dk and dl:
            districts.setdefault(dk, dl)
        ck, cl = _canonical_cuisines(v.cuisine)
        for key in ck:
            if cl:
                cuisines.setdefault(key, cl)
        for am in v.amenities or []:
            ak, al = _canonical_amenity(str(am))
            amenities.setdefault(ak, al)
    return RecommendationOptionsOut(
        districts=sorted(districts.values()),
        cuisines=sorted(cuisines.values()),
        amenities=sorted(amenities.values()),
        occasions=["Gia đình", "Sinh nhật", "Hẹn hò", "Tiếp khách", "Đặt tiệc"],
        min_budget_vnd=min(v.min_budget_vnd for v in approved),
        max_budget_vnd=max(v.max_budget_vnd for v in approved),
        max_capacity=max(v.max_capacity for v in approved),
        total_approved_venues=len(approved),
    )


def _batch_calculate_availability(
    db: Session,
    venues: list[VenueModel],
    date_value: str,
    party_size: int,
) -> dict[str, VenueAvailabilityOut]:
    if not venues:
        return {}

    target_date = date.fromisoformat(date_value)
    weekday = target_date.weekday()
    venue_ids = [v.id for v in venues]

    expire_due_reservations(db)

    settings_rows = list(
        db.scalars(
            select(VenueAvailabilitySettingsModel)
            .options(
                selectinload(VenueAvailabilitySettingsModel.operating_hours),
                selectinload(VenueAvailabilitySettingsModel.blocked_slots),
            )
            .where(VenueAvailabilitySettingsModel.venue_id.in_(venue_ids))
        ).all()
    )
    settings_by_venue = {row.venue_id: row for row in settings_rows}
    for venue in venues:
        if venue.id not in settings_by_venue:
            settings_by_venue[venue.id] = get_or_create_settings(db, venue)

    reservation_rows = list(
        db.scalars(
            select(ReservationModel).where(
                ReservationModel.venue_id.in_(venue_ids),
                ReservationModel.status.in_(ACTIVE_HOLD_STATES),
                ReservationModel.reserved_date == date_value,
            )
        ).all()
    )
    occupied_by_venue_time: dict[tuple[str, str], int] = defaultdict(int)
    for res in reservation_rows:
        occupied_by_venue_time[(res.venue_id, res.reserved_time)] += res.party_size

    out: dict[str, VenueAvailabilityOut] = {}
    for venue in venues:
        settings = settings_by_venue[venue.id]
        hour_row = next(
            (
                row
                for row in settings.operating_hours
                if row.day_of_week == weekday and row.is_active
            ),
            None,
        )
        if hour_row is None:
            out[venue.id] = VenueAvailabilityOut(
                venue_id=venue.id,
                date=date_value,
                party_size=party_size,
                slot_granularity_minutes=30,
                closed_reason="Venue is closed on this date.",
                slots=[],
            )
            continue

        active_blocks = [
            row
            for row in settings.blocked_slots
            if row.status == "Active" and row.blocked_date == target_date
        ]
        discount_map = {
            str(raw.get("time", "")): int(raw.get("discount_percent") or 0)
            for raw in (venue.available_slots or [])
            if raw.get("date") == date_value
        }

        slots: list[SlotAvailabilityItemOut] = []
        cursor = datetime.combine(target_date, hour_row.open_time)
        close = datetime.combine(target_date, hour_row.close_time)
        while cursor < close:
            slot_time = cursor.time()
            slot_key = slot_time.strftime("%H:%M")
            is_blocked = any(
                _overlaps(
                    slot_time,
                    (cursor + SLOT_STEP).time(),
                    row.start_time,
                    row.end_time,
                )
                for row in active_blocks
            )
            occupied = occupied_by_venue_time.get((venue.id, slot_key), 0)
            remaining = max(0, settings.default_slot_capacity - occupied)
            fits_party = remaining >= party_size
            status = (
                "blocked"
                if is_blocked
                else "available"
                if fits_party and remaining > 0
                else "unavailable"
            )
            slots.append(
                SlotAvailabilityItemOut(
                    time=slot_key,
                    status=status,
                    remaining_capacity=remaining,
                    total_capacity=settings.default_slot_capacity,
                    is_blocked=is_blocked,
                    discount_percent=discount_map.get(slot_key, 0),
                )
            )
            cursor += SLOT_STEP

        out[venue.id] = VenueAvailabilityOut(
            venue_id=venue.id,
            date=date_value,
            party_size=party_size,
            slot_granularity_minutes=30,
            closed_reason=None,
            slots=slots,
        )
    return out


def recommend_venues(db: Session, payload: RecommendationRequestIn) -> RecommendationResponseOut:
    started = time_mod.perf_counter()
    if not payload.consent_granted:
        raise _api_error(
            422,
            "CONSENT_REQUIRED",
            "Vui lòng xác nhận đồng ý xử lý nhu cầu trong phiên để nhận gợi ý AI, hoặc chuyển sang bộ lọc tìm kiếm F3.",
        )

    intent = _parse_intent(payload)
    _validate_intent(intent)

    approved_venues = (
        db.query(VenueModel)
        .options(selectinload(VenueModel.dishes))
        .filter(VenueModel.status == "approved")
        .all()
    )

    mandatory_keys = {_canonical_amenity(m)[0] for m in intent.mandatory_amenities}
    candidate_venues = [
        venue
        for venue in approved_venues
        if venue.max_capacity >= intent.party_size
        and (not mandatory_keys or mandatory_keys.issubset(set(_venue_amenity_keys(venue).keys())))
    ]
    availability_by_venue = _batch_calculate_availability(
        db, candidate_venues, intent.reserved_date, intent.party_size
    )

    eligible: list[_EvaluatedCandidate] = []
    nearby_time_pool: set[str] = set()

    for venue in candidate_venues:
        availability = availability_by_venue[venue.id]
        if availability.closed_reason is not None:
            continue
        slot, open_times = _pick_slot(availability, intent.reserved_time)
        if slot is None:
            if intent.reserved_time and open_times:
                req_min = time.fromisoformat(intent.reserved_time).hour * 60 + time.fromisoformat(intent.reserved_time).minute
                for t_str in open_times:
                    t_obj = time.fromisoformat(t_str)
                    if abs((t_obj.hour * 60 + t_obj.minute) - req_min) <= 60:
                        nearby_time_pool.add(t_str)
            continue
        eligible.append(_score_candidate(venue, availability, slot, open_times, intent))

    # Exact soft match check & progressive soft-constraint relaxation (AF-1)
    relaxed_constraints: list[str] = []
    selected_pool = [c for c in eligible if all(c.match_flags.values())]

    if not selected_pool and eligible:
        tiers: list[tuple[str, str]] = [
            ("query", "từ khóa món ăn/mô tả"),
            ("amenity_occasion", "dịp & tiện ích tùy chọn"),
            ("budget", "khoảng ngân sách"),
            ("cuisine", "ẩm thực"),
            ("district", "khu vực"),
        ]
        ignored: set[str] = set()
        for flag_key, label in tiers:
            ignored.add(flag_key)
            if any(not c.match_flags[flag_key] for c in eligible):
                relaxed_constraints.append(label)
            pool = [
                c
                for c in eligible
                if all(v or k in ignored for k, v in c.match_flags.items())
            ]
            if pool:
                selected_pool = pool
                break
        if not selected_pool:
            selected_pool = list(eligible)

    selected_pool.sort(
        key=lambda c: (
            -c.total_score,
            -len(c.matched_attributes),
            -float(c.venue.rating or 0.0),
            -int(c.venue.review_count or 0),
            c.venue.id,
        )
    )
    top_candidates = selected_pool[: payload.limit]

    # Explanations: optional external LLM + strict grounding + <500ms rule-based fallback
    explanation_mode: str = "deterministic"
    fallback_used = False
    fallback_reason: str | None = None
    llm_map: dict[str, str] = {}

    llm_enabled = os.getenv("F9_LLM_ENABLED", "false").strip().lower() == "true"
    if top_candidates and llm_enabled:
        try:
            llm_map = _call_llm_provider(top_candidates, intent)
            if all(
                c.venue.id in llm_map and _is_grounded_explanation(llm_map[c.venue.id], c, intent.party_size)
                for c in top_candidates
            ):
                explanation_mode = "llm_grounded"
            else:
                llm_map = {}
                explanation_mode = "rule_based_fallback"
                fallback_used = True
                fallback_reason = "llm_ungrounded_output"
        except (urllib.error.URLError, TimeoutError, ValueError, TypeError, KeyError, RuntimeError, OSError):
            llm_map = {}
            explanation_mode = "rule_based_fallback"
            fallback_used = True
            fallback_reason = "llm_provider_unavailable"

    promos_by_venue = get_active_public_promotions_by_venue(
        db, [c.venue.id for c in top_candidates]
    )
    items: list[RecommendationItemOut] = []
    for idx, c in enumerate(top_candidates, start=1):
        explanation = llm_map.get(c.venue.id) or _deterministic_explanation(c, intent.party_size)
        items.append(
            RecommendationItemOut(
                rank=idx,
                venue=_build_venue_summary_out(c.venue, promos_by_venue.get(c.venue.id, [])),
                score=c.total_score,
                score_breakdown=RecommendationScoreBreakdownOut(
                    district_score=c.district_score,
                    cuisine_score=c.cuisine_score,
                    budget_score=c.budget_score,
                    occasion_amenity_dish_score=c.occasion_amenity_dish_score,
                    quality_slot_score=c.quality_slot_score,
                    total_score=c.total_score,
                ),
                matched_attributes=c.matched_attributes,
                matched_dishes=c.matched_dishes,
                explanation=explanation,
                factual_badges=_build_factual_badges(c),
                recommended_slot=c.recommended_slot.time,
                availability_snapshot=RecommendationAvailabilitySnapshotOut(
                    date=intent.reserved_date,
                    time=c.recommended_slot.time,
                    party_size=intent.party_size,
                    remaining_capacity=c.recommended_slot.remaining_capacity,
                    total_capacity=c.recommended_slot.total_capacity,
                    available_times=c.available_times[:6],
                    discount_percent=c.slot_discount,
                    snapshot_note="Số chỗ là ảnh chụp tại thời điểm gợi ý; F5 sẽ kiểm tra lại khi bạn gửi đặt bàn.",
                ),
            )
        )

    notice: str | None = None
    if not items:
        fallback_used = True
        fallback_reason = fallback_reason or "no_eligible_venues"
        notice = (
            f"Chưa có nhà hàng đã duyệt nào còn chỗ cho {intent.party_size} khách vào "
            f"{intent.reserved_date}{f' lúc {intent.reserved_time}' if intent.reserved_time else ''}. "
            "Bạn có thể đổi giờ gợi ý hoặc chuyển sang tìm kiếm F3."
        )
    elif relaxed_constraints:
        notice = (
            "Không có nhà hàng khớp 100% toàn bộ tiêu chí; hệ thống giữ nguyên điều kiện bắt buộc "
            f"và đã nới lỏng: {', '.join(relaxed_constraints)}."
        )
    elif fallback_used:
        notice = "Dịch vụ diễn giải AI tạm gián đoạn; hệ thống đã tự động dùng gợi ý theo luật từ dữ liệu đã duyệt."

    f3_fallback = RecommendationF3FallbackOut(
        q=" ".join(intent.dish_keywords[:3]) or None,
        district=intent.district,
        cuisine=intent.cuisine,
        min_budget=intent.min_budget_vnd,
        max_budget=intent.max_budget_vnd,
        party_size=intent.party_size,
        amenity=intent.mandatory_amenities[0] if intent.mandatory_amenities else (intent.amenities[0] if intent.amenities else None),
    )

    elapsed_ms = round((time_mod.perf_counter() - started) * 1000.0, 2)
    return RecommendationResponseOut(
        items=items,
        total_eligible=len(eligible),
        parsed_intent=intent,
        relaxed_constraints=relaxed_constraints,
        suggested_times=sorted(nearby_time_pool)[:4],
        explanation_mode=explanation_mode,  # type: ignore[arg-type]
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        notice=notice,
        f3_fallback_filters=f3_fallback,
        latency_ms=elapsed_ms,
        generated_at=_now_vn(),
    )
