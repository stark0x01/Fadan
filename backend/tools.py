# -*- coding: utf-8 -*-
"""
tools.py — المحرك الرياضي الزراعي (Modeling & Tools)
=====================================================

دوال حسابية دقيقة يستدعيها الـ AI بدل ما يخمّن الأرقام، لـ 3 محاصيل: البطاطس، الطماطم، القمح.

1) الري:     ETc = Kc × ET0  (FAO-56).  ET0 من Open-Meteo (FAO Penman-Monteith) أو من
               معادلة Hargreaves لو معندناش غير الحرارة العظمى والصغرى.
               الحجم (م³) = ETc(مم) × المساحة(م²) / 1000 / كفاءة الري.
2) الأمراض:  قواعد إنذار مبكر بالساعة (حرارة + رطوبة) + حساب جرعة الرش بالمللي.
3) المال:    الخسارة المتوقعة بالجنيه لو الفلاح ما اتصرفش، وتكلفة الرش، والعائد (ROI).
               + خسارة نقص المياه بمعادلة FAO-33:  1 - Ya/Ym = Ky (1 - ETa/ETc).
4) الطقس:    Open-Meteo API (مجاني، بدون مفتاح) لمدن الدلتا والصعيد.

كل الدوال بترجع dict قابل للتحويل لـ JSON عشان تتبعت للموديل مباشرة.
آخر الملف: TOOL_SCHEMAS (تعريفات الأدوات للـ LLM) + run_tool() للتوزيع.

⚠️ الأسعار وجرعات المبيدات قيم افتراضية قابلة للتعديل (DEFAULTS بالأسفل)؛ لازم تتراجع مع
توصيات وزارة الزراعة (لجنة مبيدات الآفات الزراعية APC) وأسعار السوق المحلي قبل الإنتاج.
"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# ثوابت الوحدات
# ─────────────────────────────────────────────────────────────────────────────
KIRAT_M2 = 175.0                 # القيراط = 175 م²
KIRAT_PER_FEDDAN = 24            # الفدان = 24 قيراط
FEDDAN_M2 = KIRAT_M2 * KIRAT_PER_FEDDAN   # = 4200 م²
ARDEB_WHEAT_KG = 150.0           # أردب القمح = 150 كجم
KNAPSACK_TANK_L = 20.0           # الرشاشة الظهرية = 20 لتر

# كفاءة الري (نسبة المياه اللي بتوصل فعلاً لمنطقة الجذور)
IRRIGATION_EFFICIENCY = {
    "flood": 0.60,       # غمر / ري سطحي (الأراضي القديمة)
    "furrow": 0.65,      # خطوط / مصاطب
    "sprinkler": 0.75,   # رش
    "pivot": 0.80,       # رش محوري
    "drip": 0.90,        # تنقيط
}

# ─────────────────────────────────────────────────────────────────────────────
# بيانات المحاصيل (FAO-56 Table 11/12، معدّلة لظروف مصر)
# kc: (Kc_ini, Kc_mid, Kc_end) ، stages: أطوال المراحل بالأيام (ini, dev, mid, late)
# ky: معامل استجابة المحصول لنقص المياه للموسم كله (FAO-33)
# ─────────────────────────────────────────────────────────────────────────────
CROPS: dict[str, dict[str, Any]] = {
    "potato": {
        "name_ar": "بطاطس",
        "kc": (0.50, 1.15, 0.75),
        "stages": (25, 30, 45, 30),           # 130 يوم
        "ky": 1.10,
        "yield_per_feddan_kg": 12_000,        # متوسط ~12 طن/فدان
        "price_egp_per_kg": 8.0,              # سعر أرض المزرعة (افتراضي)
        "spray_volume_l_per_feddan": 300,
        "diseases": ["late_blight", "early_blight"],
    },
    "tomato": {
        "name_ar": "طماطم",
        "kc": (0.60, 1.15, 0.80),
        "stages": (30, 40, 40, 25),           # 135 يوم
        "ky": 1.05,
        "yield_per_feddan_kg": 20_000,        # ~20 طن/فدان (حقل مكشوف)
        "price_egp_per_kg": 7.0,
        "spray_volume_l_per_feddan": 300,
        "diseases": ["late_blight", "early_blight"],
    },
    "wheat": {
        "name_ar": "قمح",
        "kc": (0.70, 1.15, 0.30),
        "stages": (30, 30, 60, 30),           # 150 يوم
        "ky": 1.00,
        "yield_per_feddan_kg": 18 * ARDEB_WHEAT_KG,   # ~18 أردب/فدان = 2700 كجم
        "price_egp_per_kg": 2350 / ARDEB_WHEAT_KG,    # سعر توريد افتراضي 2350 ج/أردب
        "spray_volume_l_per_feddan": 200,
        "diseases": ["yellow_rust", "leaf_rust"],
    },
}

CROP_ALIASES = {
    "بطاطس": "potato", "بطاطا": "potato", "potatoes": "potato",
    "طماطم": "tomato", "قوطة": "tomato", "tomatoes": "tomato",
    "قمح": "wheat",
}

# ─────────────────────────────────────────────────────────────────────────────
# الأمراض: شروط الإنذار + المبيد الوقائي + نسبة الخسارة لو ما اترشّش
# rule: (أقل حرارة، أعلى حرارة، أقل رطوبة %) للساعة "الملائمة"
# hours_medium/high: عدد الساعات الملائمة في اليوم للوصول للمستوى
# rate: إما ml_per_100l (تركيز في المحلول) أو ml_per_feddan (جرعة ثابتة للفدان)
# loss_fraction: نسبة فقد المحصول المتوقعة لو ما اتعملش رش، حسب مستوى الخطر
# ─────────────────────────────────────────────────────────────────────────────
DISEASES: dict[str, dict[str, Any]] = {
    "late_blight": {
        "name_ar": "الندوة المتأخرة",
        "pathogen": "Phytophthora infestans",
        "rule": (15.0, 25.0, 85.0),
        "hours_medium": 6, "hours_high": 10,
        "product": "كلوروثالونيل 72% SC (وقائي)",
        "rate": {"ml_per_100l": 200},
        "product_price_egp_per_l": 700,
        "loss_fraction": {"low": 0.02, "medium": 0.20, "high": 0.50, "very_high": 0.70},
        "spray_interval_days": 7,
    },
    "early_blight": {
        "name_ar": "الندوة المبكرة",
        "pathogen": "Alternaria solani",
        "rule": (20.0, 30.0, 90.0),
        "hours_medium": 6, "hours_high": 10,
        "product": "دايفينوكونازول 25% EC",
        "rate": {"ml_per_100l": 50},
        "product_price_egp_per_l": 1400,
        "loss_fraction": {"low": 0.01, "medium": 0.10, "high": 0.25, "very_high": 0.35},
        "spray_interval_days": 10,
    },
    "yellow_rust": {
        "name_ar": "الصدأ الأصفر (المخطط)",
        "pathogen": "Puccinia striiformis",
        "rule": (7.0, 15.0, 92.0),            # ندى/بلل أوراق في جو بارد
        "hours_medium": 4, "hours_high": 6,
        "product": "بروبيكونازول 25% EC",
        "rate": {"ml_per_feddan": 200},
        "product_price_egp_per_l": 1200,
        "loss_fraction": {"low": 0.02, "medium": 0.15, "high": 0.40, "very_high": 0.55},
        "spray_interval_days": 14,
    },
    "leaf_rust": {
        "name_ar": "صدأ الأوراق (البرتقالي)",
        "pathogen": "Puccinia triticina",
        "rule": (15.0, 25.0, 92.0),
        "hours_medium": 4, "hours_high": 6,
        "product": "تيبوكونازول 25% EW",
        "rate": {"ml_per_feddan": 200},
        "product_price_egp_per_l": 1000,
        "loss_fraction": {"low": 0.01, "medium": 0.10, "high": 0.25, "very_high": 0.35},
        "spray_interval_days": 14,
    },
}

DEFAULTS = {
    "spray_efficacy": 0.80,                  # الرش الوقائي بيمنع ~80% من الخسارة
    "spray_labour_egp_per_feddan": 300,      # أجرة الرش للفدان
    "water_cost_egp_per_m3": 0.0,            # مياه الري في الأراضي القديمة غالباً مجانية
}

RISK_ORDER = ["low", "medium", "high", "very_high"]
RISK_AR = {"low": "منخفض", "medium": "متوسط", "high": "عالي", "very_high": "عالي جداً"}

# ─────────────────────────────────────────────────────────────────────────────
# مواقع الدلتا والصعيد (خط العرض، خط الطول)
# ─────────────────────────────────────────────────────────────────────────────
LOCATIONS: dict[str, dict[str, Any]] = {
    # الدلتا
    "tanta":          {"name_ar": "طنطا (الغربية)",        "region": "delta", "lat": 30.7865, "lon": 31.0004},
    "mansoura":       {"name_ar": "المنصورة (الدقهلية)",   "region": "delta", "lat": 31.0409, "lon": 31.3785},
    "kafr_el_sheikh": {"name_ar": "كفر الشيخ",            "region": "delta", "lat": 31.1107, "lon": 30.9388},
    "damanhour":      {"name_ar": "دمنهور (البحيرة)",      "region": "delta", "lat": 31.0341, "lon": 30.4682},
    "zagazig":        {"name_ar": "الزقازيق (الشرقية)",    "region": "delta", "lat": 30.5877, "lon": 31.5020},
    "shebin_el_kom":  {"name_ar": "شبين الكوم (المنوفية)", "region": "delta", "lat": 30.5583, "lon": 31.0118},
    "benha":          {"name_ar": "بنها (القليوبية)",      "region": "delta", "lat": 30.4660, "lon": 31.1848},
    # الصعيد ومصر الوسطى
    "beni_suef":      {"name_ar": "بني سويف",             "region": "upper", "lat": 29.0661, "lon": 31.0994},
    "fayoum":         {"name_ar": "الفيوم",               "region": "upper", "lat": 29.3084, "lon": 30.8428},
    "minya":          {"name_ar": "المنيا",               "region": "upper", "lat": 28.1099, "lon": 30.7503},
    "asyut":          {"name_ar": "أسيوط",                "region": "upper", "lat": 27.1809, "lon": 31.1837},
    "sohag":          {"name_ar": "سوهاج",                "region": "upper", "lat": 26.5591, "lon": 31.6948},
    "qena":           {"name_ar": "قنا",                  "region": "upper", "lat": 26.1551, "lon": 32.7160},
    "luxor":          {"name_ar": "الأقصر",               "region": "upper", "lat": 25.6872, "lon": 32.6396},
    "aswan":          {"name_ar": "أسوان",                "region": "upper", "lat": 24.0889, "lon": 32.8998},
}
LOCATION_ALIASES = {
    "طنطا": "tanta", "الغربية": "tanta", "المنصورة": "mansoura", "الدقهلية": "mansoura",
    "كفر الشيخ": "kafr_el_sheikh", "دمنهور": "damanhour", "البحيرة": "damanhour",
    "الزقازيق": "zagazig", "الشرقية": "zagazig", "شبين الكوم": "shebin_el_kom",
    "المنوفية": "shebin_el_kom", "بنها": "benha", "القليوبية": "benha",
    "بني سويف": "beni_suef", "الفيوم": "fayoum", "المنيا": "minya", "أسيوط": "asyut",
    "اسيوط": "asyut", "سوهاج": "sohag", "قنا": "qena", "الأقصر": "luxor", "الاقصر": "luxor",
    "أسوان": "aswan", "اسوان": "aswan",
    "delta": "tanta", "الدلتا": "tanta", "upper": "asyut", "الصعيد": "asyut",
}


# ═════════════════════════════════════════════════════════════════════════════
# أدوات مساعدة
# ═════════════════════════════════════════════════════════════════════════════
def _crop(crop: str) -> tuple[str, dict[str, Any]]:
    key = CROP_ALIASES.get(crop.strip(), crop.strip().lower())
    if key not in CROPS:
        raise ValueError(f"محصول غير مدعوم: {crop!r}. المتاح: {list(CROPS)}")
    return key, CROPS[key]


def _location(location: str) -> tuple[str, dict[str, Any]]:
    key = LOCATION_ALIASES.get(location.strip(), location.strip().lower().replace(" ", "_"))
    if key not in LOCATIONS:
        raise ValueError(f"مكان غير معروف: {location!r}. المتاح: {list(LOCATIONS)}")
    return key, LOCATIONS[key]


def _as_date(d: str | date | None) -> date:
    if d is None:
        return date.today()
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return date.fromisoformat(str(d)[:10])


def kirat_to_m2(area_kirat: float) -> float:
    return area_kirat * KIRAT_M2


def kirat_to_feddan(area_kirat: float) -> float:
    return area_kirat / KIRAT_PER_FEDDAN


# ═════════════════════════════════════════════════════════════════════════════
# 1) الري
# ═════════════════════════════════════════════════════════════════════════════
def extraterrestrial_radiation(latitude_deg: float, day_of_year: int) -> float:
    """Ra بالـ MJ/m²/day — FAO-56 المعادلات 21–25."""
    phi = math.radians(latitude_deg)
    dr = 1 + 0.033 * math.cos(2 * math.pi * day_of_year / 365)
    delta = 0.409 * math.sin(2 * math.pi * day_of_year / 365 - 1.39)
    ws = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(delta))))
    gsc = 0.0820
    return (24 * 60 / math.pi) * gsc * dr * (
        ws * math.sin(phi) * math.sin(delta) + math.cos(phi) * math.cos(delta) * math.sin(ws)
    )


def et0_hargreaves(t_max: float, t_min: float, latitude_deg: float, day_of_year: int) -> float:
    """البخر-نتح المرجعي ET0 (مم/يوم) من الحرارة فقط — Hargreaves-Samani (FAO-56 eq. 52)."""
    if t_max < t_min:
        t_max, t_min = t_min, t_max
    ra_mm = 0.408 * extraterrestrial_radiation(latitude_deg, day_of_year)
    t_mean = (t_max + t_min) / 2
    return max(0.0, 0.0023 * (t_mean + 17.8) * math.sqrt(t_max - t_min) * ra_mm)


def crop_coefficient(crop: str, days_after_planting: int) -> dict[str, Any]:
    """Kc حسب عمر المحصول (منحنى FAO-56 الخطي)."""
    _, c = _crop(crop)
    kc_ini, kc_mid, kc_end = c["kc"]
    l_ini, l_dev, l_mid, l_late = c["stages"]
    d = max(0, int(days_after_planting))
    if d <= l_ini:
        return {"kc": kc_ini, "stage": "initial", "stage_ar": "إنبات/بداية"}
    if d <= l_ini + l_dev:
        kc = kc_ini + (d - l_ini) / l_dev * (kc_mid - kc_ini)
        return {"kc": round(kc, 3), "stage": "development", "stage_ar": "نمو خضري"}
    if d <= l_ini + l_dev + l_mid:
        return {"kc": kc_mid, "stage": "mid", "stage_ar": "منتصف الموسم/تزهير"}
    season = l_ini + l_dev + l_mid + l_late
    d = min(d, season)
    kc = kc_mid + (d - (l_ini + l_dev + l_mid)) / l_late * (kc_end - kc_mid)
    return {"kc": round(kc, 3), "stage": "late", "stage_ar": "نضج/نهاية الموسم"}


def effective_rain_mm(rain_mm: float) -> float:
    """المطر الفعّال اليومي: أقل من 5 مم بيتبخر، والباقي 80% منه مفيد."""
    return 0.8 * rain_mm if rain_mm >= 5 else 0.0


def irrigation_requirement(
    crop: str,
    area_kirat: float,
    t_max: float,
    t_min: float,
    days_after_planting: int,
    latitude: float = 30.8,
    on_date: str | date | None = None,
    method: str = "flood",
    et0_mm: float | None = None,
    rain_mm: float = 0.0,
    days: int = 1,
) -> dict[str, Any]:
    """
    كمية مياه الري المطلوبة (م³) لمساحة بالقيراط.
    لو et0_mm مش متاح (من Open-Meteo) بيتحسب من الحرارة بمعادلة Hargreaves.
    days: عدد الأيام اللي هتتغطى بالرية (مثلاً 7 لو الري كل أسبوع).
    """
    key, c = _crop(crop)
    if method not in IRRIGATION_EFFICIENCY:
        raise ValueError(f"طريقة ري غير معروفة: {method}. المتاح: {list(IRRIGATION_EFFICIENCY)}")
    if area_kirat <= 0:
        raise ValueError("المساحة لازم تكون أكبر من صفر")
    d = _as_date(on_date)
    source = "open-meteo (FAO Penman-Monteith)"
    if et0_mm is None:
        et0_mm = et0_hargreaves(t_max, t_min, latitude, d.timetuple().tm_yday)
        source = "Hargreaves (من درجة الحرارة)"
    kc = crop_coefficient(key, days_after_planting)
    etc_mm = kc["kc"] * et0_mm
    net_mm = max(0.0, etc_mm - effective_rain_mm(rain_mm))
    eff = IRRIGATION_EFFICIENCY[method]
    area_m2 = kirat_to_m2(area_kirat)
    net_m3 = net_mm * area_m2 / 1000
    gross_m3 = net_m3 / eff
    return {
        "crop": key, "crop_ar": c["name_ar"],
        "area_kirat": area_kirat, "area_m2": area_m2,
        "stage": kc["stage"], "stage_ar": kc["stage_ar"], "kc": kc["kc"],
        "et0_mm_day": round(et0_mm, 2), "et0_source": source,
        "etc_mm_day": round(etc_mm, 2),
        "effective_rain_mm": round(effective_rain_mm(rain_mm), 2),
        "method": method, "efficiency": eff,
        "net_m3_per_day": round(net_m3, 2),
        "gross_m3_per_day": round(gross_m3, 2),
        "days": days,
        "gross_m3_total": round(gross_m3 * days, 2),
        "m3_per_kirat_per_day": round(gross_m3 / area_kirat, 3),
        "message_ar": (
            f"{c['name_ar']} ({kc['stage_ar']}) على {area_kirat:g} قيراط: محتاج حوالي "
            f"{gross_m3 * days:.1f} م³ مياه لمدة {days} يوم بالري {method} "
            f"(ETc = {etc_mm:.1f} مم/يوم)."
        ),
    }


def water_stress_loss(
    crop: str, area_kirat: float, applied_m3: float, required_m3: float,
    price_egp_per_kg: float | None = None,
) -> dict[str, Any]:
    """خسارة نقص المياه — FAO-33:  1 - Ya/Ym = Ky × (1 - ETa/ETc)."""
    key, c = _crop(crop)
    if required_m3 <= 0:
        raise ValueError("required_m3 لازم يكون أكبر من صفر")
    ratio = max(0.0, min(1.0, applied_m3 / required_m3))
    yield_loss = max(0.0, min(1.0, c["ky"] * (1 - ratio)))
    price = price_egp_per_kg if price_egp_per_kg is not None else c["price_egp_per_kg"]
    feddan = kirat_to_feddan(area_kirat)
    lost_kg = c["yield_per_feddan_kg"] * feddan * yield_loss
    return {
        "crop": key, "ky": c["ky"], "water_supply_ratio": round(ratio, 3),
        "yield_loss_pct": round(yield_loss * 100, 1),
        "lost_kg": round(lost_kg), "loss_egp": round(lost_kg * price),
        "message_ar": f"نقص المياه بنسبة {(1 - ratio) * 100:.0f}% ممكن يقلّل المحصول {yield_loss * 100:.0f}% "
                      f"(≈ {lost_kg * price:,.0f} جنيه).",
    }


# ═════════════════════════════════════════════════════════════════════════════
# 2) الإنذار المبكر للأمراض
# ═════════════════════════════════════════════════════════════════════════════
def is_favorable_hour(disease: str, temp_c: float, rh_pct: float) -> bool:
    t_lo, t_hi, rh_min = DISEASES[disease]["rule"]
    return t_lo <= temp_c <= t_hi and rh_pct >= rh_min


def disease_risk_point(crop: str, temp_c: float, rh_pct: float) -> dict[str, Any]:
    """فحص لحظي سريع: قراءة واحدة (حرارة + رطوبة). مثال: رطوبة > 85% و 15–25° = خطر ندوة متأخرة."""
    key, c = _crop(crop)
    alerts = []
    for dz in c["diseases"]:
        if is_favorable_hour(dz, temp_c, rh_pct):
            alerts.append({"disease": dz, "disease_ar": DISEASES[dz]["name_ar"], "risk": "high",
                           "risk_ar": RISK_AR["high"]})
    return {"crop": key, "temp_c": temp_c, "rh_pct": rh_pct, "alerts": alerts,
            "at_risk": bool(alerts)}


def disease_risk_from_hourly(
    crop: str, times: list[str], temps: list[float], rhs: list[float],
) -> dict[str, Any]:
    """
    تقييم الخطر يوم بيوم من بيانات ساعية (Open-Meteo hourly).
    - بنعد الساعات الملائمة للمرض في كل يوم.
    - يومين ورا بعض "عالي" ⇒ عالي جداً (فكرة Smith Period للندوة المتأخرة).
    """
    key, c = _crop(crop)
    if not (len(times) == len(temps) == len(rhs)):
        raise ValueError("times/temps/rhs لازم يكونوا نفس الطول")
    out: dict[str, Any] = {"crop": key, "diseases": {}}
    for dz in c["diseases"]:
        cfg = DISEASES[dz]
        per_day: dict[str, int] = {}
        for t, temp, rh in zip(times, temps, rhs):
            if temp is None or rh is None:
                continue
            day = t[:10]
            per_day.setdefault(day, 0)
            if is_favorable_hour(dz, temp, rh):
                per_day[day] += 1
        days_out = []
        prev_high = False
        for day, hrs in sorted(per_day.items()):
            if hrs >= cfg["hours_high"]:
                level = "very_high" if prev_high else "high"
                prev_high = True
            else:
                level = "medium" if hrs >= cfg["hours_medium"] else "low"
                prev_high = False
            days_out.append({"date": day, "favorable_hours": hrs, "risk": level,
                             "risk_ar": RISK_AR[level]})
        peak = max((d["risk"] for d in days_out), key=RISK_ORDER.index, default="low")
        first_alert = next((d["date"] for d in days_out if d["risk"] != "low"), None)
        out["diseases"][dz] = {
            "disease_ar": cfg["name_ar"], "pathogen": cfg["pathogen"],
            "rule": {"temp_c": [cfg["rule"][0], cfg["rule"][1]], "rh_min_pct": cfg["rule"][2]},
            "peak_risk": peak, "peak_risk_ar": RISK_AR[peak],
            "first_alert_date": first_alert, "days": days_out,
        }
    overall = max((v["peak_risk"] for v in out["diseases"].values()), key=RISK_ORDER.index, default="low")
    out["overall_risk"] = overall
    out["overall_risk_ar"] = RISK_AR[overall]
    return out


def spray_dose(crop: str, disease: str, area_kirat: float,
               spray_volume_l_per_feddan: float | None = None) -> dict[str, Any]:
    """جرعة الرش الوقائي: إجمالي المبيد بالمللي + كمية المياه + المللي لكل رشاشة 20 لتر."""
    key, c = _crop(crop)
    if disease not in DISEASES:
        raise ValueError(f"مرض غير معروف: {disease}. المتاح: {list(DISEASES)}")
    dz = DISEASES[disease]
    feddan = kirat_to_feddan(area_kirat)
    vol_per_feddan = spray_volume_l_per_feddan or c["spray_volume_l_per_feddan"]
    water_l = vol_per_feddan * feddan
    rate = dz["rate"]
    if "ml_per_100l" in rate:
        total_ml = rate["ml_per_100l"] * water_l / 100
        rate_txt = f"{rate['ml_per_100l']:g} مللي / 100 لتر مياه"
    else:
        total_ml = rate["ml_per_feddan"] * feddan
        rate_txt = f"{rate['ml_per_feddan']:g} مللي / فدان"
    tanks = water_l / KNAPSACK_TANK_L
    ml_per_tank = total_ml / tanks if tanks else 0.0
    product_cost = total_ml / 1000 * dz["product_price_egp_per_l"]
    labour = DEFAULTS["spray_labour_egp_per_feddan"] * feddan
    return {
        "crop": key, "disease": disease, "disease_ar": dz["name_ar"],
        "product": dz["product"], "rate": rate_txt,
        "area_kirat": area_kirat, "area_feddan": round(feddan, 3),
        "water_l": round(water_l, 1),
        "total_product_ml": round(total_ml, 1),
        "knapsack_tanks_20l": round(tanks, 1),
        "ml_per_20l_tank": round(ml_per_tank, 1),
        "repeat_every_days": dz["spray_interval_days"],
        "cost_egp": {"product": round(product_cost), "labour": round(labour),
                     "total": round(product_cost + labour)},
        "message_ar": (
            f"رش وقائي ضد {dz['name_ar']}: {dz['product']} بمعدل {rate_txt}. "
            f"لمساحة {area_kirat:g} قيراط: {total_ml:.0f} مللي مبيد في {water_l:.0f} لتر مياه "
            f"(≈ {ml_per_tank:.0f} مللي لكل رشاشة 20 لتر). كرّر كل {dz['spray_interval_days']} أيام لو الجو استمر."
        ),
        "disclaimer_ar": "الالتزام بتعليمات العبوة وتوصيات وزارة الزراعة وفترة الأمان قبل الحصاد.",
    }


# ═════════════════════════════════════════════════════════════════════════════
# 3) الحسابات المالية
# ═════════════════════════════════════════════════════════════════════════════
def financial_loss(
    crop: str, disease: str, risk_level: str, area_kirat: float,
    price_egp_per_kg: float | None = None, yield_per_feddan_kg: float | None = None,
) -> dict[str, Any]:
    """الخسارة المتوقعة بالجنيه لو الفلاح ما اتصرفش + تكلفة الرش + صافي الفايدة والعائد ROI."""
    key, c = _crop(crop)
    if risk_level not in RISK_ORDER:
        raise ValueError(f"مستوى خطر غير معروف: {risk_level}")
    dz = DISEASES[disease]
    feddan = kirat_to_feddan(area_kirat)
    price = price_egp_per_kg if price_egp_per_kg is not None else c["price_egp_per_kg"]
    yld = yield_per_feddan_kg if yield_per_feddan_kg is not None else c["yield_per_feddan_kg"]
    expected_revenue = yld * feddan * price
    loss_frac = dz["loss_fraction"][risk_level]
    loss_no_action = expected_revenue * loss_frac
    spray = spray_dose(key, disease, area_kirat)
    spray_cost = spray["cost_egp"]["total"] if risk_level != "low" else 0
    avoided = loss_no_action * DEFAULTS["spray_efficacy"] if risk_level != "low" else 0.0
    net_benefit = avoided - spray_cost
    roi = (net_benefit / spray_cost) if spray_cost else None
    return {
        "crop": key, "disease": disease, "risk": risk_level, "risk_ar": RISK_AR[risk_level],
        "area_kirat": area_kirat,
        "assumptions": {"yield_per_feddan_kg": yld, "price_egp_per_kg": round(price, 2),
                        "loss_fraction_if_untreated": loss_frac,
                        "spray_efficacy": DEFAULTS["spray_efficacy"]},
        "expected_revenue_egp": round(expected_revenue),
        "loss_if_no_action_egp": round(loss_no_action),
        "spray_cost_egp": spray_cost,
        "loss_avoided_egp": round(avoided),
        "net_benefit_egp": round(net_benefit),
        "roi_x": round(roi, 1) if roi is not None else None,
        "message_ar": (
            f"لو ما اترشّش ({dz['name_ar']} – خطر {RISK_AR[risk_level]}): خسارة متوقعة ≈ {loss_no_action:,.0f} جنيه "
            f"من دخل {expected_revenue:,.0f} جنيه. الرش يكلّف {spray_cost:,.0f} جنيه ويوفّر ≈ {avoided:,.0f} جنيه"
            + (f" — كل جنيه في الرش بيرجّع {avoided / spray_cost:.0f} جنيه." if spray_cost else ".")
        ),
    }


# ═════════════════════════════════════════════════════════════════════════════
# 4) Open-Meteo
# ═════════════════════════════════════════════════════════════════════════════
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


def get_weather(latitude: float, longitude: float, forecast_days: int = 7,
                past_days: int = 0, timeout: float = 15.0) -> dict[str, Any]:
    """طقس حقيقي من Open-Meteo (بدون مفتاح). بيرجّع بيانات يومية + ساعية بتوقيت القاهرة."""
    params = {
        "latitude": latitude, "longitude": longitude,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "et0_fao_evapotranspiration,relative_humidity_2m_mean",
        "hourly": "temperature_2m,relative_humidity_2m,precipitation",
        "timezone": "Africa/Cairo",
        "forecast_days": max(1, min(16, int(forecast_days))),
        "past_days": max(0, min(92, int(past_days))),
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "agri-tools/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise RuntimeError(f"فشل الاتصال بـ Open-Meteo: {e}") from e
    if data.get("error"):
        raise RuntimeError(f"Open-Meteo error: {data.get('reason')}")
    return {"latitude": data["latitude"], "longitude": data["longitude"],
            "daily": data["daily"], "hourly": data["hourly"]}


def get_weather_for_location(location: str, forecast_days: int = 7, past_days: int = 0) -> dict[str, Any]:
    key, loc = _location(location)
    w = get_weather(loc["lat"], loc["lon"], forecast_days, past_days)
    w.update({"location": key, "location_ar": loc["name_ar"], "region": loc["region"]})
    d = w["daily"]
    w["summary"] = [
        {"date": d["time"][i], "t_max": d["temperature_2m_max"][i], "t_min": d["temperature_2m_min"][i],
         "rh_mean": (d.get("relative_humidity_2m_mean") or [None] * len(d["time"]))[i],
         "rain_mm": d["precipitation_sum"][i], "et0_mm": d["et0_fao_evapotranspiration"][i]}
        for i in range(len(d["time"]))
    ]
    return w


# ═════════════════════════════════════════════════════════════════════════════
# 5) التقرير الشامل (الأداة الرئيسية للـ AI)
# ═════════════════════════════════════════════════════════════════════════════
def farm_advisory(
    crop: str, area_kirat: float, location: str, planting_date: str,
    irrigation_method: str = "flood", forecast_days: int = 7,
    weather: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    طقس حقيقي ⇒ احتياج المياه لكل يوم ⇒ مخاطر الأمراض ⇒ جرعة الرش ⇒ الخسارة/العائد بالجنيه.
    weather: ممكن تبعت نتيجة get_weather_for_location جاهزة (مفيد للاختبار/الكاش).
    """
    key, c = _crop(crop)
    loc_key, loc = _location(location)
    w = weather or get_weather_for_location(loc_key, forecast_days)
    planted = _as_date(planting_date)

    irrigation_days = []
    total_m3 = 0.0
    for day in w["summary"]:
        d = _as_date(day["date"])
        r = irrigation_requirement(
            key, area_kirat, day["t_max"], day["t_min"], (d - planted).days,
            latitude=loc["lat"], on_date=d, method=irrigation_method,
            et0_mm=day.get("et0_mm"), rain_mm=day.get("rain_mm") or 0.0,
        )
        total_m3 += r["gross_m3_per_day"]
        irrigation_days.append({"date": day["date"], "t_max": day["t_max"], "t_min": day["t_min"],
                                "et0_mm": r["et0_mm_day"], "kc": r["kc"], "stage_ar": r["stage_ar"],
                                "m3": r["gross_m3_per_day"]})

    h = w["hourly"]
    risk = disease_risk_from_hourly(key, h["time"], h["temperature_2m"], h["relative_humidity_2m"])

    actions = []
    total_loss = total_avoided = total_cost = 0.0
    for dz, info in risk["diseases"].items():
        if info["peak_risk"] == "low":
            continue
        fin = financial_loss(key, dz, info["peak_risk"], area_kirat)
        dose = spray_dose(key, dz, area_kirat)
        total_loss += fin["loss_if_no_action_egp"]
        total_avoided += fin["loss_avoided_egp"]
        total_cost += fin["spray_cost_egp"]
        actions.append({"disease": dz, "disease_ar": info["disease_ar"], "risk": info["peak_risk"],
                        "risk_ar": info["peak_risk_ar"], "spray_before": info["first_alert_date"],
                        "dose": dose, "financial": fin})

    return {
        "crop": key, "crop_ar": c["name_ar"], "area_kirat": area_kirat,
        "area_feddan": round(kirat_to_feddan(area_kirat), 3),
        "location": loc_key, "location_ar": loc["name_ar"], "region": loc["region"],
        "irrigation": {"method": irrigation_method, "days": irrigation_days,
                       "total_m3": round(total_m3, 1)},
        "disease_risk": risk,
        "actions": actions,
        "money": {"loss_if_no_action_egp": round(total_loss), "spray_cost_egp": round(total_cost),
                  "loss_avoided_egp": round(total_avoided),
                  "net_benefit_egp": round(total_avoided - total_cost)},
        "data_source": "Open-Meteo (open-meteo.com) — FAO-56 / FAO-33",
    }


# ═════════════════════════════════════════════════════════════════════════════
# تعريفات الأدوات للـ LLM (JSON Schema — صيغة tool use القياسية)
# ═════════════════════════════════════════════════════════════════════════════
_CROP_ENUM = list(CROPS)
_LOC_ENUM = list(LOCATIONS)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "farm_advisory",
        "description": "التقرير الكامل لمزرعة: يسحب الطقس الحقيقي، ويحسب مياه الري بالمتر المكعب، "
                       "ومخاطر الأمراض، وجرعة الرش بالمللي، والخسارة المتوقعة بالجنيه. استخدمها أولاً.",
        "input_schema": {
            "type": "object",
            "properties": {
                "crop": {"type": "string", "enum": _CROP_ENUM},
                "area_kirat": {"type": "number", "description": "المساحة بالقيراط (1 قيراط = 175 م²، الفدان = 24 قيراط)"},
                "location": {"type": "string", "enum": _LOC_ENUM},
                "planting_date": {"type": "string", "description": "تاريخ الزراعة YYYY-MM-DD"},
                "irrigation_method": {"type": "string", "enum": list(IRRIGATION_EFFICIENCY), "default": "flood"},
                "forecast_days": {"type": "integer", "minimum": 1, "maximum": 16, "default": 7},
            },
            "required": ["crop", "area_kirat", "location", "planting_date"],
        },
    },
    {
        "name": "irrigation_requirement",
        "description": "احتياج مياه الري بالمتر المكعب لمحصول حسب المساحة بالقيراط ودرجة الحرارة وعمر النبات.",
        "input_schema": {
            "type": "object",
            "properties": {
                "crop": {"type": "string", "enum": _CROP_ENUM},
                "area_kirat": {"type": "number"},
                "t_max": {"type": "number", "description": "الحرارة العظمى °م"},
                "t_min": {"type": "number", "description": "الحرارة الصغرى °م"},
                "days_after_planting": {"type": "integer"},
                "latitude": {"type": "number", "default": 30.8},
                "method": {"type": "string", "enum": list(IRRIGATION_EFFICIENCY), "default": "flood"},
                "days": {"type": "integer", "default": 1, "description": "عدد الأيام اللي تغطيها الرية"},
            },
            "required": ["crop", "area_kirat", "t_max", "t_min", "days_after_planting"],
        },
    },
    {
        "name": "disease_risk_point",
        "description": "فحص سريع لخطر الأمراض من قراءة حرارة ورطوبة واحدة.",
        "input_schema": {
            "type": "object",
            "properties": {"crop": {"type": "string", "enum": _CROP_ENUM},
                           "temp_c": {"type": "number"}, "rh_pct": {"type": "number"}},
            "required": ["crop", "temp_c", "rh_pct"],
        },
    },
    {
        "name": "spray_dose",
        "description": "جرعة الرش الوقائي بالمللي وكمية المياه وعدد الرشاشات وتكلفتها.",
        "input_schema": {
            "type": "object",
            "properties": {"crop": {"type": "string", "enum": _CROP_ENUM},
                           "disease": {"type": "string", "enum": list(DISEASES)},
                           "area_kirat": {"type": "number"}},
            "required": ["crop", "disease", "area_kirat"],
        },
    },
    {
        "name": "financial_loss",
        "description": "الخسارة المالية المتوقعة بالجنيه لو الفلاح ما رشّش، وتكلفة الرش، والعائد.",
        "input_schema": {
            "type": "object",
            "properties": {"crop": {"type": "string", "enum": _CROP_ENUM},
                           "disease": {"type": "string", "enum": list(DISEASES)},
                           "risk_level": {"type": "string", "enum": RISK_ORDER},
                           "area_kirat": {"type": "number"},
                           "price_egp_per_kg": {"type": "number"}},
            "required": ["crop", "disease", "risk_level", "area_kirat"],
        },
    },
    {
        "name": "water_stress_loss",
        "description": "خسارة المحصول (نسبة وجنيه) لو المياه اللي اتروت أقل من المطلوب (FAO-33).",
        "input_schema": {
            "type": "object",
            "properties": {"crop": {"type": "string", "enum": _CROP_ENUM},
                           "area_kirat": {"type": "number"},
                           "applied_m3": {"type": "number"}, "required_m3": {"type": "number"}},
            "required": ["crop", "area_kirat", "applied_m3", "required_m3"],
        },
    },
    {
        "name": "get_weather_for_location",
        "description": "الطقس الحقيقي (حرارة، رطوبة، مطر، ET0) لمدينة في الدلتا أو الصعيد من Open-Meteo.",
        "input_schema": {
            "type": "object",
            "properties": {"location": {"type": "string", "enum": _LOC_ENUM},
                           "forecast_days": {"type": "integer", "minimum": 1, "maximum": 16, "default": 7}},
            "required": ["location"],
        },
    },
]

_DISPATCH = {
    "farm_advisory": farm_advisory,
    "irrigation_requirement": irrigation_requirement,
    "disease_risk_point": disease_risk_point,
    "spray_dose": spray_dose,
    "financial_loss": financial_loss,
    "water_stress_loss": water_stress_loss,
    "get_weather_for_location": lambda **kw: {
        k: v for k, v in get_weather_for_location(**kw).items() if k != "hourly"  # الساعي كبير على الموديل
    },
}


def run_tool(name: str, arguments: dict[str, Any] | str) -> str:
    """ينفّذ أداة باسمها ويرجّع JSON string (جاهز يتبعت كـ tool_result). الأخطاء بترجع كـ {"error": ...}."""
    if isinstance(arguments, str):
        arguments = json.loads(arguments or "{}")
    fn = _DISPATCH.get(name)
    if fn is None:
        return json.dumps({"error": f"أداة غير معروفة: {name}"}, ensure_ascii=False)
    try:
        return json.dumps(fn(**arguments), ensure_ascii=False)
    except Exception as e:  # noqa: BLE001 — نرجّع الخطأ للموديل بدل ما البرنامج يقع
        return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    report = farm_advisory("potato", area_kirat=12, location="tanta", planting_date="2026-10-20")
    print(json.dumps(report, ensure_ascii=False, indent=2))
