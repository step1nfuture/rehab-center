from flask import Blueprint, render_template, request

bp = Blueprint("public", __name__)

# Учебные данные. Публичный каталог не связан с учётными записями.
SERVICES = (
    ("Консультация реабилитолога", "Обсуждение целей и составление плана восстановления.", 50, 2500),
    ("Лечебная физкультура", "Индивидуальное занятие с инструктором ЛФК.", 45, 1800),
    ("Занятие на тренажёрах", "Настройка оборудования и тренировка под наблюдением специалиста.", 30, 1200),
    ("Повторная консультация", "Разбор результатов занятий и корректировка плана.", 30, 1500),
)
PAGES = {
    "services": ("Услуги", [(name, desc, f"{mins} мин") for name, desc, mins, _ in SERVICES]),
    "prices": ("Цены", [(name, f"{mins} мин", f"{price} ₽") for name, _, mins, price in SERVICES]),
    "specialists": ("Специалисты", [
        ("Анна Белова", "Реабилитолог", "Первичные и повторные консультации"),
        ("Михаил Орлов", "Инструктор ЛФК", "Лечебная физкультура"),
        ("Елена Власова", "Инструктор по механотерапии", "Занятия на тренажёрах"),
    ]),
    "contacts": ("Контакты", [
        ("Адрес", "г. Москва, ул. Учебная, д. 12", "Вход со стороны двора"),
        ("Регистратура", "Телефон +7 (000) 000-00-00", "info@rehab.example"),
        ("Часы работы", "Пн–Пт с 08:00 до 20:00", "Сб с 09:00 до 15:00, Вс — выходной"),
    ]),
}


@bp.app_context_processor
def navigation():
    return {"sections": {key: title for key, (title, _) in PAGES.items()}}


def section(key):
    title, rows = PAGES[key]
    return render_template("section.html", title=title, rows=rows, key=key)


for slug in PAGES:
    bp.add_url_rule("/" + slug, endpoint=slug, view_func=section, defaults={"key": slug})


def normalize(value):
    return value.casefold().replace("ё", "е")


@bp.get("/search")
def search():
    query = request.args.get("q", "").strip()
    if len(query) > 100:
        return render_template("search.html", query="", error="Введите до 100 символов."), 400
    words = normalize(query).split()
    results = []
    if words:
        for key, (title, rows) in PAGES.items():
            for number, row in enumerate(rows, 1):
                content = normalize(" ".join((title, *row)))
                if all(word in content for word in words):
                    results.append((key, title, number, row))
    return render_template("search.html", query=query, results=results)
