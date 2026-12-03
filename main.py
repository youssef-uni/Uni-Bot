import os
import time
import json
import logging
import re
import traceback
import requests
import xml.etree.ElementTree as ET
from io import BytesIO
from datetime import datetime, timezone
from pypdf import PdfReader

# ============================================================
# Uni-Bot | Stable + Diagnostics + Safe Self-Healing
# Required Railway variables:
# TELEGRAM_BOT_TOKEN, GEMINI_API_KEY
# Optional: GEMINI_MODEL (default gemini-2.5-flash), ADMIN_USER_ID
# ============================================================

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "").strip()

TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
GEMINI_API = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger("unibot")

HTTP = requests.Session()
HTTP.headers.update({"User-Agent": "Uni-Bot/1.0 (educational assistant)"})
user_modes = {}
user_colleges = {}

MAIN_KEYBOARD = {
    "keyboard": [
        [{"text": "🎓 الكليات"}, {"text": "🔬 البحث العلمي"}],
        [{"text": "📄 PDF والملخصات"}, {"text": "🧪 التدريب العملي"}],
        [{"text": "📅 مخطط الدراسة"}]
    ],
    "resize_keyboard": True
}
BACK_KEYBOARD = {"keyboard": [[{"text": "🏠 القائمة الرئيسية"}]], "resize_keyboard": True}
COLLEGES = [
    "هندسة", "طب", "علوم الحاسب", "ذكاء اصطناعي",
    "نظم المعلومات", "تجارة", "حقوق", "علوم", "آداب", "صيدلة",
    "أسنان", "تمريض", "زراعة", "تربية"
]
MAX_TELEGRAM_TEXT = 3900
MAX_PDF_BYTES = 15 * 1024 * 1024
MAX_PDF_PAGES = 60
MAX_PDF_CHARS = 35000


def log_error(component, exc):
    # Do not log tokens, API keys, user document contents, or full prompts.
    logger.exception("Component failure: %s | %s", component, type(exc).__name__)


def safe_error_text(exc):
    # Hide request URLs that may contain bot tokens.
    msg = str(exc)
    msg = re.sub(r"https://api\.telegram\.org/bot[^/\s]+", "Telegram API", msg)
    msg = re.sub(r"AIza[A-Za-z0-9_-]{20,}", "[REDACTED]", msg)
    return msg[:300]


def request_with_retry(method, url, *, attempts=3, timeout=30, **kwargs):
    last_exc = None
    for attempt in range(attempts):
        try:
            resp = HTTP.request(method, url, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp
        except (requests.RequestException, TimeoutError) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 5))
    raise last_exc


def telegram_request(method, payload=None, files=None, timeout=40):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN غير مضبوط في Railway.")
    url = f"{TELEGRAM_API}/{method}"
    # Telegram polling must not retry blindly; retry for normal API requests.
    resp = request_with_retry("POST", url, attempts=2, timeout=timeout,
                              data=payload, files=files)
    result = resp.json()
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result.get("result")


def send_message(chat_id, text, keyboard=None):
    text = str(text or "").strip() or "لم أتمكن من إعداد رد."
    chunks = [text[i:i + MAX_TELEGRAM_TEXT] for i in range(0, len(text), MAX_TELEGRAM_TEXT)]
    for i, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk}
        if i == len(chunks) - 1 and keyboard:
            payload["reply_markup"] = json.dumps(keyboard, ensure_ascii=False)
        telegram_request("sendMessage", payload=payload)


def ask_gemini(prompt, *, temperature=0.25, max_tokens=2200):
    if not GEMINI_KEY:
        return "⚠️ مفتاح Gemini غير مضبوط. راجع متغير GEMINI_API_KEY في Railway."
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens
        }
    }
    try:
        resp = request_with_retry(
            "POST", GEMINI_API, attempts=3, timeout=75,
            params={"key": GEMINI_KEY}, json=payload
        )
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            block = data.get("promptFeedback", {}).get("blockReason")
            return f"لم ينتج النموذج إجابة. {('سبب الحظر: ' + str(block)) if block else 'حاول صياغة السؤال بشكل مختلف.'}"
        parts = candidates[0].get("content", {}).get("parts", [])
        answer = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
        return answer or "وصل رد فارغ من نموذج الذكاء الاصطناعي؛ حاول مرة أخرى."
    except requests.RequestException as exc:
        log_error("Gemini request", exc)
        return "⚠️ تعذر الاتصال بالذكاء الاصطناعي بعد محاولات تلقائية. حاول بعد قليل."
    except (KeyError, TypeError, ValueError) as exc:
        log_error("Gemini response parsing", exc)
        return "⚠️ وصل رد غير متوقع من خدمة الذكاء الاصطناعي. حاول مرة أخرى."


def prompt_accuracy_rules():
    return (
        "قواعد الدقة: لا تخترع حقائق أو مراجع أو أرقامًا أو روابط. "
        "ميّز بين الحقائق والاستنتاجات والافتراضات. إذا كانت المعلومة غير مؤكدة "
        "أو لا تملك بيانات كافية فقل ذلك صراحة. عند المسائل الحسابية اكتب خطوات الحل "
        "ثم راجع الناتج. أجب باللغة العربية الواضحة ما لم يطلب المستخدم لغة أخرى."
    )


def college_prompt(college, question):
    return (
        f"أنت مساعد تعليمي متخصص في مجال {college}. "
        "اشرح بطريقة مناسبة لمستوى الطالب، وقدم أمثلة أو خطوات حل عند الحاجة. "
        + prompt_accuracy_rules() +
        "\nلا تدّعِ أنك مصدر رسمي للجامعة. السؤال:\n" + question
    )


def practical_training(college, request_text):
    prompt = (
        f"أنت مدرب عملي في {college}. أنشئ تدريبًا تفاعليًا متدرجًا. "
        "حدد هدف التدريب، المتطلبات، خطوات المهمة، مثال توضيحي، تمرين للطالب، "
        "معايير تقييم واضحة، ثم أخطاء شائعة. لا تزعم أن الطالب نفذ أي شيء. "
        + prompt_accuracy_rules() + "\nطلب الطالب:\n" + request_text
    )
    return ask_gemini(prompt, temperature=0.25, max_tokens=2400)


def make_study_plan(request_text):
    prompt = (
        "أنت مخطط دراسة. أنشئ خطة عملية واقعية في جدول/قائمة: المادة، المهمة، "
        "الوقت، الأولوية، فترات راحة، ومراجعة. لا تفترض أوقاتًا أو مواد غير مذكورة؛ "
        "وضح أي افتراضات واسأل عن البيانات الناقصة عند الحاجة. "
        + prompt_accuracy_rules() + "\nتفاصيل الطالب:\n" + request_text
    )
    return ask_gemini(prompt, temperature=0.2, max_tokens=2200)


def search_pubmed(query, limit=5):
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    try:
        s = request_with_retry(
            "GET", base + "esearch.fcgi", attempts=2, timeout=25,
            params={"db": "pubmed", "term": query, "retmax": limit, "retmode": "json"}
        )
        ids = s.json().get("esearchresult", {}).get("idlist", [])
        if not ids:
            return "PubMed: لا توجد نتائج مناسبة ظاهرة لهذا الاستعلام."
        f = request_with_retry(
            "GET", base + "efetch.fcgi", attempts=2, timeout=30,
            params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}
        )
        root = ET.fromstring(f.text)
        entries = root.findall(".//PubmedArticle")
        out = ["📚 PubMed (بيانات من قاعدة المصدر):"]
        for article in entries:
            title = " ".join(article.findtext(".//ArticleTitle", default="").split())
            abstract_parts = article.findall(".//Abstract/AbstractText")
            abstract = " ".join(" ".join(p.itertext()).strip() for p in abstract_parts)
            pmid = article.findtext(".//PMID", default="")
            year = article.findtext(".//PubDate/Year", default="")
            if not year:
                medline_date = article.findtext(".//PubDate/MedlineDate", default="")
                year = medline_date[:4] if medline_date else "غير متاح"
            if title:
                out.append(f"• {title}\nالسنة: {year}\n"
                           f"ملخص: {(abstract[:550] + '…') if len(abstract) > 550 else (abstract or 'غير متاح')}\n"
                           f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/")
        return "\n\n".join(out)
    except (requests.RequestException, ET.ParseError, ValueError) as exc:
        log_error("PubMed", exc)
        return "تعذر الاتصال بـ PubMed أو قراءة بياناته بعد محاولات تلقائية."


def search_arxiv(query, limit=5):
    try:
        resp = request_with_retry(
            "GET", "https://export.arxiv.org/api/query", attempts=2, timeout=30,
            params={"search_query": f"all:{query}", "start": 0, "max_results": limit}
        )
        root = ET.fromstring(resp.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns)
        if not entries:
            return "arXiv: لا توجد نتائج لهذا الاستعلام."
        out = ["📄 arXiv (مستودع أبحاث):"]
        for entry in entries:
            title = " ".join((entry.findtext("atom:title", default="", namespaces=ns)).split())
            summary = " ".join((entry.findtext("atom:summary", default="", namespaces=ns)).split())
            link = entry.findtext("atom:id", default="", namespaces=ns)
            published = entry.findtext("atom:published", default="", namespaces=ns)
            year = published[:4] if published else "غير متاح"
            if title:
                out.append(f"• {title}\nالسنة: {year}\nملخص: {summary[:450]}{'…' if len(summary)>450 else ''}\n{link}")
        return "\n\n".join(out)
    except (requests.RequestException, ET.ParseError) as exc:
        log_error("arXiv", exc)
        return "تعذر الاتصال بـ arXiv أو قراءة نتائجه بعد محاولات تلقائية."


def scientific_research(query):
    if len(query.strip()) < 3:
        return "اكتب موضوع البحث بكلمات أوضح (3 أحرف على الأقل)."
    # Use Gemini only to suggest a compact English query, never as a source of citations.
    translated = ask_gemini(
        "حوّل موضوع البحث التالي إلى استعلام إنجليزي مختصر مناسب لقواعد البحث العلمي. "
        "أخرج الاستعلام فقط دون شرح أو مراجع. لا توسّع الموضوع.\n" + query,
        temperature=0.0, max_tokens=120
    )
    if translated.startswith("⚠️") or translated.startswith("لم ينتج"):
        search_query = query
    else:
        search_query = translated.strip().strip('"')
    pubmed = search_pubmed(search_query, limit=5)
    arxiv = search_arxiv(search_query, limit=5)
    return (
        "🔎 موضوع البحث الأصلي: " + query + "\n"
        "🧭 استعلام البحث المستخدم: " + search_query + "\n\n"
        + pubmed + "\n\n" + arxiv
        + "\n\nتنبيه: النتائج من قواعد البحث وليست ضمانًا أن كل نتيجة تطابق الموضوع تمامًا. "
          "راجع الملخص والرابط الأصلي قبل الاستشهاد."
    )


def download_telegram_file(file_id):
    info = telegram_request("getFile", payload={"file_id": file_id})
    path = info.get("file_path")
    if not path:
        raise RuntimeError("Telegram لم يرجع مسار الملف.")
    url = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{path}"
    response = request_with_retry("GET", url, attempts=2, timeout=60)
    if len(response.content) > MAX_PDF_BYTES:
        raise ValueError("حجم الملف أكبر من الحد الآمن المسموح به.")
    return response.content, os.path.basename(path)


def summarize_pdf(pdf_bytes):
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:
                return "الملف محمي بكلمة مرور، لا أستطيع قراءة محتواه."
        pages = reader.pages
        if len(pages) > MAX_PDF_PAGES:
            return f"الملف يحتوي {len(pages)} صفحة. الحد الحالي للقراءة {MAX_PDF_PAGES} صفحة؛ أرسل نسخة أقصر."
        text_pages = []
        for page in pages:
            try:
                text_pages.append(page.extract_text() or "")
            except Exception:
                text_pages.append("")
        full_text = "\n".join(text_pages).strip()
        if not full_text:
            return ("لم أستخرج نصًا. غالبًا الملف صور/مسح ضوئي ويحتاج OCR، "
                    "أو أن النص غير قابل للاستخراج.")
        if len(full_text) > MAX_PDF_CHARS:
            full_text = full_text[:MAX_PDF_CHARS]
            truncation_note = "ملاحظة: تم اقتصار النص المستخرج على الحد المتاح."
        else:
            truncation_note = ""
        prompt = (
            "أنت مساعد أكاديمي تلخص ملفًا قدمه الطالب. اعتمد على النص فقط ولا تضف "
            "معلومات خارجية. إذا كان النص ناقصًا أو غير واضح، وضّح ذلك. "
            "اكتب: (1) فكرة عامة، (2) ملخصًا في 10 نقاط قدر الإمكان، "
            "(3) أهم المصطلحات وتعريفاتها كما وردت، (4) خمس أسئلة مراجعة مع إجابات مختصرة، "
            "(5) أي أجزاء غير واضحة أو نقص في النص. لا تخترع محتوى.\n\n"
            + truncation_note + "\nالنص:\n" + full_text
        )
        return ask_gemini(prompt, temperature=0.15, max_tokens=2800)
    except Exception as exc:
        log_error("PDF", exc)
        return "تعذر قراءة ملف PDF. تأكد أنه ملف سليم وغير محمي وحاول مجددًا."


def is_admin(user_id):
    return bool(ADMIN_USER_ID) and str(user_id) == ADMIN_USER_ID


def run_diagnostics():
    checks = []
    checks.append(("Telegram token configured", bool(TELEGRAM_TOKEN)))
    checks.append(("Gemini key configured", bool(GEMINI_KEY)))
    checks.append(("Gemini model configured", bool(GEMINI_MODEL)))
    checks.append(("PDF library available", PdfReader is not None))
    # Quick endpoint checks (no API key printed)
    if TELEGRAM_TOKEN:
        try:
            request_with_retry("GET", f"{TELEGRAM_API}/getMe", attempts=1, timeout=12)
            checks.append(("Telegram API reachable/token valid", True))
        except Exception as e:
            checks.append(("Telegram API reachable/token valid", False))
            log_error("Diagnostic Telegram", e)
    if GEMINI_KEY:
        try:
            r = request_with_retry("POST", GEMINI_API, attempts=1, timeout=25,
                                 params={"key": GEMINI_KEY},
                                 json={"contents":[{"parts":[{"text":"Reply with OK only."}]}],
                                       "generationConfig":{"maxOutputTokens":20}})
            body = r.json()
            ok = bool(body.get("candidates"))
            checks.append(("Gemini model/API test", ok))
        except Exception as e:
            checks.append(("Gemini model/API test", False))
            log_error("Diagnostic Gemini", e)
    return checks


def run_self_tests():
    """Offline smoke tests for core code paths; no paid API calls."""
    tests = []
    try:
        tests.append(("College list populated", bool(COLLEGES)))
        tests.append(("Keyboard contains main sections", all(
            label in str(MAIN_KEYBOARD) for label in
            ["الكليات", "البحث العلمي", "PDF والملخصات", "التدريب العملي", "مخطط الدراسة"]
        )))
        tests.append(("College prompt builder", "هندسة" in college_prompt("هندسة", "اختبار")))
        tests.append(("Training prompt builder", "تدريب" in practical_training.__doc__ or callable(practical_training)))
        tests.append(("Study-plan function available", callable(make_study_plan)))
        tests.append(("Research functions available", callable(search_pubmed) and callable(search_arxiv)))
        tests.append(("PDF reader available", callable(summarize_pdf) and PdfReader is not None))
        tests.append(("Admin diagnostics available", callable(run_diagnostics)))
    except Exception as exc:
        log_error("offline self-tests", exc)
        tests.append(("Self-test execution", False))
    return tests


def self_test_report():
    tests = run_self_tests()
    passed = sum(1 for _, ok in tests if ok)
    lines = ["🧪 اختبارات Uni-Bot الداخلية", f"النتيجة: {passed}/{len(tests)} ناجحة"]
    lines.extend([f"{'✅' if ok else '❌'} {name}" for name, ok in tests])
    lines.append("هذه اختبارات تشغيل أساسية وليست اختبار جودة إجابات أو اختبار ضغط.")
    return "\n".join(lines)


def diagnostic_report():
    checks = run_diagnostics()
    status = "✅ ناجح" if all(ok for _, ok in checks) else "⚠️ توجد مشكلات"
    lines = ["🧰 تقرير تشخيص Uni-Bot", status,
             "وقت التقرير: " + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")]
    lines.extend([f"{'✅' if ok else '❌'} {name}" for name, ok in checks])
    lines.append("\nالإصلاح الذاتي الآمن: إعادة المحاولة، معالجة الأخطاء، والتحقق من الخدمات مفعّل.")
    lines.append("تعديل كود التشغيل تلقائيًا غير مفعّل؛ أي تعديل برمجي يحتاج اختبار ومراجعة قبل النشر.")
    return "\n".join(lines)


def handle_message(message):
    chat_id = message.get("chat", {}).get("id")
    user_id = message.get("from", {}).get("id")
    text = (message.get("text") or "").strip()
    if not chat_id or not user_id:
        return

    if text in ("/start", "/menu", "🏠 القائمة الرئيسية"):
        user_modes.pop(user_id, None)
        user_colleges.pop(user_id, None)
        send_message(chat_id, "أهلًا بك في Uni-Bot 🎓\nاختر القسم:", MAIN_KEYBOARD)
        return

    # Admin-only commands; commands are not shown in student keyboard.
    if text in ("/diagnose", "/health", "/report"):
        if not is_admin(user_id):
            send_message(chat_id, "الأمر متاح للإدارة فقط.")
            return
        send_message(chat_id, diagnostic_report(), MAIN_KEYBOARD)
        return
    if text == "/test_all":
        if not is_admin(user_id):
            send_message(chat_id, "الأمر متاح للإدارة فقط.")
            return
        send_message(chat_id, self_test_report(), MAIN_KEYBOARD)
        return
    if text == "/repair":
        if not is_admin(user_id):
            send_message(chat_id, "الأمر متاح للإدارة فقط.")
            return
        send_message(
            chat_id,
            "🛠 الإصلاح الآمن مفعّل: سأعيد محاولة الاتصالات وأتعامل مع فشل الخدمات. "
            "أما تعديل الكود نفسه فلا يتم تلقائيًا حتى لا تتعطل النسخة الحية. "
            "استخدم /diagnose لمعرفة حالة الخدمات.",
            MAIN_KEYBOARD
        )
        return

    if text == "🎓 الكليات":
        user_modes[user_id] = "college"
        rows = [[{"text": c}] for c in COLLEGES] + [[{"text": "🏠 القائمة الرئيسية"}]]
        send_message(chat_id, "اختر الكلية أو التخصص:", {"keyboard": rows, "resize_keyboard": True})
        return
    if text in COLLEGES:
        user_colleges[user_id] = text
        user_modes[user_id] = "college_question"
        send_message(chat_id, f"تم اختيار {text}. اكتب سؤالك:", BACK_KEYBOARD)
        return
    if text == "🔬 البحث العلمي":
        user_modes[user_id] = "research"
        send_message(chat_id, "اكتب موضوع البحث أو الكلمات المفتاحية. سأحاول البحث في PubMed وarXiv.", BACK_KEYBOARD)
        return
    if text == "📄 PDF والملخصات":
        user_modes[user_id] = "pdf"
        send_message(chat_id, "أرسل ملف PDF كملف/Document (وليس صورة). سأستخرج النص وألخصه.", BACK_KEYBOARD)
        return
    if text == "🧪 التدريب العملي":
        user_modes[user_id] = "training"
        college = user_colleges.get(user_id, "التخصص الجامعي")
        send_message(chat_id, f"اكتب المهارة أو الموضوع الذي تريد التدريب عليه في {college}:", BACK_KEYBOARD)
        return
    if text == "📅 مخطط الدراسة":
        user_modes[user_id] = "planner"
        send_message(chat_id, "اكتب المواد، وقتك المتاح، المواعيد النهائية والامتحانات:", BACK_KEYBOARD)
        return

    mode = user_modes.get(user_id)
    if message.get("document") and mode == "pdf":
        doc = message["document"]
        name = doc.get("file_name", "")
        mime = doc.get("mime_type", "")
        if not name.lower().endswith(".pdf") and mime != "application/pdf":
            send_message(chat_id, "الملف ليس PDF. أرسل ملف PDF صالحًا.", BACK_KEYBOARD)
            return
        if doc.get("file_size", 0) > MAX_PDF_BYTES:
            send_message(chat_id, "حجم الملف أكبر من الحد الحالي (15 ميجابايت). أرسل ملفًا أصغر.", BACK_KEYBOARD)
            return
        send_message(chat_id, "📥 استلمت الملف. جارٍ الفحص واستخراج النص والتلخيص...")
        try:
            data, _ = download_telegram_file(doc["file_id"])
            result = summarize_pdf(data)
            send_message(chat_id, result, MAIN_KEYBOARD)
        except Exception as exc:
            log_error("PDF file handling", exc)
            send_message(chat_id, "تعذر معالجة الملف. جرّب ملف PDF آخر أو نسخة أصغر.", MAIN_KEYBOARD)
        user_modes.pop(user_id, None)
        return

    if not text:
        send_message(chat_id, "أرسل رسالة نصية أو اختر قسمًا من القائمة.", MAIN_KEYBOARD)
        return
    if mode == "research":
        send_message(chat_id, "🔎 جارٍ البحث في المصادر...")
        result = scientific_research(text)
        send_message(chat_id, result, MAIN_KEYBOARD)
    elif mode == "college_question":
        college = user_colleges.get(user_id, "التخصص الجامعي")
        send_message(chat_id, "🧠 جارٍ إعداد إجابة تعليمية...")
        send_message(chat_id, ask_gemini(college_prompt(college, text)), MAIN_KEYBOARD)
    elif mode == "training":
        college = user_colleges.get(user_id, "التخصص الجامعي")
        send_message(chat_id, "🧪 جارٍ إعداد التدريب...")
        send_message(chat_id, practical_training(college, text), MAIN_KEYBOARD)
    elif mode == "planner":
        send_message(chat_id, "📅 جارٍ إعداد الخطة...")
        send_message(chat_id, make_study_plan(text), MAIN_KEYBOARD)
    else:
        send_message(chat_id, "اختر قسمًا من القائمة أولًا، أو اكتب /start.", MAIN_KEYBOARD)


def main():
    if not TELEGRAM_TOKEN:
        raise SystemExit("أضف TELEGRAM_BOT_TOKEN في متغيرات Railway.")
    if not GEMINI_KEY:
        logger.warning("GEMINI_API_KEY is missing; AI functions will show configuration warning.")
    try:
        telegram_request("deleteWebhook", payload={"drop_pending_updates": "true"})
    except Exception as exc:
        log_error("deleteWebhook", exc)

    logger.info("Uni-Bot starting; model=%s", GEMINI_MODEL)
    offset = None
    while True:
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset
            updates = telegram_request("getUpdates", payload=params, timeout=35)
            for update in updates or []:
                offset = update.get("update_id", 0) + 1
                msg = update.get("message")
                if msg:
                    try:
                        handle_message(msg)
                    except Exception as exc:
                        log_error("message handler", exc)
                        cid = msg.get("chat", {}).get("id")
                        if cid:
                            try:
                                send_message(cid, "حدث خطأ غير متوقع. تم تسجيله دون إظهار بيانات حساسة. حاول مرة أخرى.", MAIN_KEYBOARD)
                            except Exception:
                                logger.exception("Could not send error message")
        except KeyboardInterrupt:
            logger.info("Uni-Bot stopped by keyboard.")
            break
        except Exception as exc:
            log_error("polling", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
