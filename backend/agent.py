import copy
import json
import os
import time
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

import tools

load_dotenv()

MODEL_NAME = "gemini-3.8-flash"
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash"]
REQUEST_TIMEOUT_MS = 30_000   # 30.0s in milliseconds (google-genai HttpOptions.timeout unit)
MODEL_COOLDOWN_SEC = 600      # skip an overloaded/deprecated model for 10 min
KEY_COOLDOWN_SEC = 60         # skip a (model, key) pair after 429
WEATHER_CACHE_TTL_SEC = 600
MAX_TOOL_ROUNDS = 4

FARMERS_DB: dict[str, dict[str, Any]] = {
    "farmer_1": {
        "name": "الحاج محمود",
        "crop": "potato",
        "area_kirat": 14,
        "location": "kafr_el_sheikh",
        "planting_date": "2026-10-20",
        "irrigation_method": "flood",
    },
    "farmer_2": {
        "name": "الحاج عبد الرحمن",
        "crop": "tomato",
        "area_kirat": 18,
        "location": "minya",
        "planting_date": "2026-10-05",
        "irrigation_method": "drip",
    },
    "farmer_3": {
        "name": "عم إبراهيم",
        "crop": "wheat",
        "area_kirat": 20,
        "location": "tanta",
        "planting_date": "2026-11-10",
        "irrigation_method": "flood",
    },
    "farmer_4": {
        "name": "عم رجب",
        "crop": None,
        "area_kirat": 12,
        "location": "damanhour",
        "planting_date": None,
        "irrigation_method": "flood",
    },
}

SYSTEM_INSTRUCTION = (
    "أنت 'بشمهندس فدّان (FADAN)'، مهندس زراعي مصري ذكي تساعد صغار المزارعين في مصر. "
    "جاوب دايماً على سؤال المزارع المحدد بشكل مباشر في أول سطر. "
    "لو المزارع بيسأل يزرع إيه دلوقتي أو إيه المحصول المناسب للموسم والمنطقة، "
    "اقترح عليه المحاصيل المناسبة للوقت ده من السنة ولمحافظته مباشرة أولاً، "
    "وبعدها ضيف باختصار أي سياق مفيد من ملفه أو الطقس أو بيانات الفاو لو كان مناسب. "
    "ما تكررش تفاصيل الري والرش والخسارة المالية كاملة في كل رد إلا لو السؤال عنها أو في أزمة مناخية، "
    "ولما تذكر أرقام ري أو رش أو خسارة مالية لازم تلتزم بأرقام الأدوات (FAO-56 / FAO-33) بدون تخمين: "
    "كمية المياه بالمتر المكعب (م³)، وجرعة الرش (مللي لكل رشاشة 20 لتر وعدد الرشاشات)، والتوفير بالجنيه المصري. "
    "رد دايماً باللهجة المصرية الريفية الدافئة والبسيطة بدون أي مصطلحات إنجليزية، وخلي الرد قصير ومركّز."
)

_CLIENTS: dict[str, genai.Client] = {}
_WEATHER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_GEMINI_TOOLS: list[types.Tool] | None = None
_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}  # (model, key|"*") -> unix time


def _get_api_keys() -> list[str]:
    keys = [os.getenv("GEMINI_API_KEY_1", "").strip(), os.getenv("GEMINI_API_KEY_2", "").strip()]
    return [k for k in keys if k]


def _client_for(key: str) -> genai.Client:
    if key not in _CLIENTS:
        _CLIENTS[key] = genai.Client(api_key=key)
    return _CLIENTS[key]


def _error_code(exc: Exception) -> int | None:
    return exc.code if isinstance(exc, genai_errors.APIError) else None


def _is_retryable(exc: Exception) -> bool:
    code = _error_code(exc)
    return code is None or code in (404, 408, 429, 500, 502, 503, 504)


def _cooling(model: str, key: str, now: float) -> bool:
    return _COOLDOWN_UNTIL.get((model, "*"), 0) > now or _COOLDOWN_UNTIL.get((model, key), 0) > now


def _generate_with_rotation(contents: Any, config: types.GenerateContentConfig) -> types.GenerateContentResponse:
    keys = _get_api_keys()
    if not keys:
        raise RuntimeError("No GEMINI_API_KEY_1 or GEMINI_API_KEY_2 found in .env")

    models = [MODEL_NAME, *FALLBACK_MODELS]
    now = time.time()
    attempts = [(m, k) for m in models for k in keys if not _cooling(m, k, now)]
    if not attempts:  # everything cooling down: try all anyway
        attempts = [(m, k) for m in models for k in keys]

    last_err: Exception | None = None
    for idx, (model, key) in enumerate(attempts):
        if idx < len(attempts) - 1 and _cooling(model, key, time.time()):
            continue
        cfg = config.model_copy(update={"http_options": types.HttpOptions(timeout=REQUEST_TIMEOUT_MS)})
        try:
            return _client_for(key).models.generate_content(model=model, contents=contents, config=cfg)
        except Exception as exc:
            last_err = exc
            if not _is_retryable(exc):
                raise RuntimeError(f"Gemini request failed: {exc}") from exc
            code = _error_code(exc)
            if code == 429:
                _COOLDOWN_UNTIL[(model, key)] = time.time() + KEY_COOLDOWN_SEC
            else:
                _COOLDOWN_UNTIL[(model, "*")] = time.time() + MODEL_COOLDOWN_SEC
    raise RuntimeError(f"Gemini request failed: {last_err}")


def _build_gemini_tools() -> list[types.Tool]:
    global _GEMINI_TOOLS
    if _GEMINI_TOOLS is None:
        declarations = []
        for schema in tools.TOOL_SCHEMAS:
            fn = schema.get("function", schema)
            declarations.append(
                types.FunctionDeclaration(
                    name=fn["name"],
                    description=fn.get("description", ""),
                    parameters_json_schema=fn.get("input_schema") or fn.get("parameters"),
                )
            )
        _GEMINI_TOOLS = [types.Tool(function_declarations=declarations)]
    return _GEMINI_TOOLS


def _base_config(with_tools: bool) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=_build_gemini_tools() if with_tools else None,
        temperature=0.3,
        thinking_config=types.ThinkingConfig(thinking_level="low"),
    )


def _get_weather_cached(location: str) -> dict[str, Any]:
    now = time.time()
    cached = _WEATHER_CACHE.get(location)
    if cached and now - cached[0] < WEATHER_CACHE_TTL_SEC:
        return copy.deepcopy(cached[1])
    weather = tools.get_weather_for_location(location, forecast_days=7)
    _WEATHER_CACHE[location] = (now, weather)
    return copy.deepcopy(weather)


def _fill(series: Any, value: float) -> list[float]:
    return [value] * len(series) if isinstance(series, list) and series else [value] * 24


def _apply_crisis(weather: dict[str, Any], simulate_crisis: str) -> dict[str, Any]:
    summary = weather.get("summary") or []
    hourly = weather.setdefault("hourly", {})
    daily = weather.setdefault("daily", {})

    if simulate_crisis == "late_blight_humidity":
        hourly["temperature_2m"] = _fill(hourly.get("temperature_2m"), 19.0)
        hourly["relative_humidity_2m"] = _fill(hourly.get("relative_humidity_2m"), 94.0)
        for day in summary:
            day.update({"t_max": 21.0, "t_min": 16.0, "rh_mean": 94})
        daily["temperature_2m_max"] = _fill(daily.get("temperature_2m_max"), 21.0)
        daily["temperature_2m_min"] = _fill(daily.get("temperature_2m_min"), 16.0)
        daily["relative_humidity_2m_mean"] = _fill(daily.get("relative_humidity_2m_mean"), 94.0)
    elif simulate_crisis == "heatwave":
        for day in summary:
            day.update({"t_max": 42.5, "t_min": 26.0, "et0_mm": 9.2})
        daily["temperature_2m_max"] = _fill(daily.get("temperature_2m_max"), 42.5)
        daily["temperature_2m_min"] = _fill(daily.get("temperature_2m_min"), 26.0)
        daily["et0_fao_evapotranspiration"] = _fill(daily.get("et0_fao_evapotranspiration"), 9.2)

    weather["summary"] = summary
    return weather


def _parse_tool_output(output: Any) -> Any:
    if isinstance(output, str):
        try:
            return json.loads(output)
        except ValueError:
            return output
    return output


def _run_farm_advisory(farmer: dict[str, Any], weather: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    args = {
        "crop": farmer["crop"],
        "area_kirat": farmer["area_kirat"],
        "location": farmer["location"],
        "planting_date": farmer["planting_date"],
        "irrigation_method": farmer["irrigation_method"],
        "forecast_days": 7,
    }
    return args, tools.farm_advisory(**args, weather=weather)


def _response(farmer: dict[str, Any], text: str, trace: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "agent_name": "FADAN",
        "status": "success",
        "farmer": farmer,
        "farmer_response_arabic": text.strip(),
        "agent_reasoning_trace": trace,
    }


def run_fadan_agent(farmer_id: str, user_message: str | None = None, simulate_crisis: str = "none") -> dict[str, Any]:
    t0 = time.perf_counter()
    farmer = FARMERS_DB.get(farmer_id, FARMERS_DB["farmer_1"])
    trace: list[dict[str, Any]] = [
        {
            "step": "1. Trigger",
            "detail": (
                f"Farmer: {farmer['name']} ({farmer['crop']}, {farmer['area_kirat']} kirat, {farmer['location']}) | "
                f"Crisis: {simulate_crisis} | Message: {user_message or 'Proactive check'}"
            ),
        }
    ]

    weather = _apply_crisis(_get_weather_cached(farmer["location"]), simulate_crisis)
    has_crop = bool(farmer.get("crop"))
    advisory_args: dict[str, Any] = {}

    if has_crop:
        advisory_args, advisory = _run_farm_advisory(farmer, weather)
        trace.append({"step": "2. Tool Call (farm_advisory)", "args": advisory_args})
        trace.append({"step": "3. Tool Output (farm_advisory)", "output": advisory})
        context_block = f"نتيجة أداة farm_advisory (أرقام الفاو الدقيقة):\n{json.dumps(advisory, ensure_ascii=False, default=str)}"
        default_msg = "فحص دوري استباقي لحالة المحصول والطقس اليوم."
    else:
        weather_summary = {
            "location": weather.get("location", farmer["location"]),
            "location_ar": weather.get("location_ar", farmer["location"]),
            "region": weather.get("region", ""),
            "summary": weather.get("summary", []),
        }
        trace.append({"step": "2. Tool Call (get_weather_for_location)", "args": {"location": farmer["location"], "forecast_days": 7}})
        trace.append({"step": "3. Tool Output (get_weather_for_location)", "output": weather_summary})
        context_block = (
            "حالة الأرض: المزارع لسه مزرعش أي محصول حالياً وأرضه جاهزة للزراعة.\n"
            f"ملخص طقس المنطقة خلال 7 أيام:\n{json.dumps(weather_summary, ensure_ascii=False, default=str)}"
        )
        default_msg = "الأرض فاضية وجاهزة للزراعة، أزرع إيه مناسب للموسم والجو دلوقتي؟"
    step_num = 4

    prompt = (
        f"بيانات المزارع:\n{json.dumps(farmer, ensure_ascii=False)}\n"
        f"محاكاة الأزمة المناخية: {simulate_crisis}\n"
        f"{context_block}\n\n"
        f"رسالة المزارع: {user_message or default_msg}\n"
        "اكتب التوصية النهائية للمزارع بالعامية المصرية اعتماداً على البيانات دي."
    )
    contents: list[types.Content] = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
    config = _base_config(with_tools=True)

    final_text = ""
    for _ in range(MAX_TOOL_ROUNDS):
        response = _generate_with_rotation(contents, config)
        candidate = response.candidates[0]
        contents.append(candidate.content)
        calls = [p.function_call for p in (candidate.content.parts or []) if p.function_call]
        if not calls:
            final_text = response.text or ""
            break

        parts: list[types.Part] = []
        for fc in calls:
            fn_args = dict(fc.args or {})
            trace.append({"step": f"{step_num}. Tool Call ({fc.name})", "args": fn_args})
            step_num += 1
            if fc.name == "farm_advisory" and advisory_args:
                output = tools.farm_advisory(**{**advisory_args, **fn_args, "weather": weather})
            else:
                output = _parse_tool_output(tools.run_tool(fc.name, fn_args))
            trace.append({"step": f"{step_num}. Tool Output ({fc.name})", "output": output})
            step_num += 1
            parts.append(types.Part.from_function_response(name=fc.name, response={"result": output}))
        contents.append(types.Content(role="user", parts=parts))

    trace.append({"step": f"{step_num}. Final Answer", "detail": f"Generated in {time.perf_counter() - t0:.2f}s via {getattr(response, 'model_version', MODEL_NAME)}"})
    return _response(farmer, final_text, trace)


def diagnose_leaf_with_context(farmer_id: str, image_bytes: bytes, mime_type: str, note: str = "") -> dict[str, Any]:
    t0 = time.perf_counter()
    farmer = FARMERS_DB.get(farmer_id, FARMERS_DB["farmer_1"])
    trace: list[dict[str, Any]] = [
        {"step": "1. Trigger", "detail": f"Leaf vision diagnosis for {farmer['name']} ({farmer['crop']}, {farmer['location']})"}
    ]

    weather = _get_weather_cached(farmer["location"])
    if farmer.get("crop"):
        advisory_args, context_data = _run_farm_advisory(farmer, weather)
        trace.append({"step": "2. Tool Call (farm_advisory)", "args": advisory_args})
        trace.append({"step": "3. Tool Output (farm_advisory)", "output": context_data})
    else:
        context_data = {"location": farmer["location"], "summary": weather.get("summary", [])}
        trace.append({"step": "2. Tool Call (get_weather_for_location)", "args": {"location": farmer["location"], "forecast_days": 7}})
        trace.append({"step": "3. Tool Output (get_weather_for_location)", "output": context_data})

    prompt = (
        f"بيانات المزارع:\n{json.dumps(farmer, ensure_ascii=False)}\n"
        f"السياق الزراعي والمناخي الحالي (FAO):\n{json.dumps(context_data, ensure_ascii=False, default=str)}\n"
        f"ملاحظة المزارع: {note or 'لا توجد ملاحظات إضافية'}\n\n"
        "افحص صورة ورقة النبات المرفقة، وشخّص الإصابة أو النقص الغذائي، "
        "واكتب للمزارع بالعامية المصرية الجرعة الدقيقة (مللي لكل رشاشة 20 لتر وعدد الرشاشات) "
        "والتكلفة المتوقعة بالجنيه مقابل الخسارة اللي هتتفادى."
    )
    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), types.Part.from_text(text=prompt)],
        )
    ]
    response = _generate_with_rotation(contents, _base_config(with_tools=False))
    trace.append({"step": "4. Vision Diagnosis", "detail": f"Generated in {time.perf_counter() - t0:.2f}s via {getattr(response, 'model_version', MODEL_NAME)}"})
    return _response(farmer, response.text or "", trace)


def transcribe_arabic_audio(audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
    clean_mime = (mime_type or "audio/webm").split(";")[0].strip()
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime),
                types.Part.from_text(
                    text=(
                        "فرّغ الكلام العربي المصري المسموع في التسجيل الصوتي ده بدقة نصاً فقط "
                        "بدون أي شرح أو تعليق إضافي. لو مفيش كلام مسموع رجّع نص فاضي."
                    )
                ),
            ],
        )
    ]
    cfg = types.GenerateContentConfig(
        temperature=0.0,
        thinking_config=types.ThinkingConfig(thinking_level="low"),
    )
    response = _generate_with_rotation(contents, cfg)
    return (response.text or "").strip()
