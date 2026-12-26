"""Conservative template triage; no AI and no claim of semantic completeness."""
import hashlib
import json
import re


def feedback_fingerprint(feedback):
    fields = {key: feedback.get(key) for key in (
        "id", "productValuation", "text", "pros", "cons", "answer", "productDetails",
    )}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def manual_review_reason(feedback, response_text):
    rating = int(feedback.get("productValuation") or 0)
    text = " ".join(str(feedback.get(key) or "") for key in ("text", "pros", "cons")).lower()
    if rating not in (4, 5):
        return "Низкий или неизвестный рейтинг — ответ должен подготовить человек"
    if re.search(r"аллерг|ожог|травм|отрав|токсич|опасн|брак|слома|возврат|вернут|мошенн|суд|refund|broken|injur|burn", text):
        return "Претензия к безопасности, качеству или возврату — требуется человек"
    if re.search(r"[\w.+-]+@[\w.-]+\.[a-zа-я]{2,}|(?:\+7|8)[\s(\-]*\d{3}[\s)\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}", text):
        return "В отзыве возможны контактные данные — требуется человек"
    if re.search(r"гарантир|верн[её]м.*деньг|точно.*безопас|100\s*%.*безопас", response_text.lower()):
        return "Шаблон содержит гарантию или обещание — требуется ручное утверждение"
    return ""
