import re
from datetime import date

from test_security_validation import PASSWORD, login, make_app
from app.services.auth import register_patient


def test_directory_and_search():
    client = make_app().test_client()
    for path in ("/", "/prices", "/services", "/contacts", "/specialists", "/search"):
        assert client.get(path).status_code == 200
    for term, link in (("ТРЕНАЖЕРАХ", "services"), ("1800", "prices"),
                       ("орлов лфк", "specialists"), ("телефон", "contacts")):
        result = client.get("/search", query_string={"q": term})
        assert f'/{link}#entry-' in result.text
    result = client.get("/search", query_string={"q": "<script>alert(1)</script>"})
    assert "<script>alert" not in result.text and "Ничего не найдено" in result.text
    assert client.get("/search", query_string={"q": "x"*101}).status_code == 400
    assert "Введите название" in client.get("/search?q=+++").text


def test_role_links_and_private_data():
    app = make_app()
    with app.app_context():
        assert register_patient("patient-one", PASSWORD, "Смирнов Иван", date(1990, 1, 1))
    for role, label in (("patient", "Мои планы восстановления"),
                        ("admin", "Панель администратора"),
                        ("therapist", "Назначенные мне заявки")):
        client = app.test_client()
        username = role + "-one"
        if role != "patient":
            result = app.test_cli_runner().invoke(args=["create-" + role, username],
                                                  input=PASSWORD + chr(10) + PASSWORD + chr(10))
            assert result.exit_code == 0
        assert login(client, username).status_code == 302
        page = client.get("/auth/account")
        assert label in page.text
        assert ("Журнал аудита" in page.text) == (role == "admin")
        for path in re.findall('href="([^"]+)"', page.text):
            assert client.get(path).status_code == 200, path
        assert "Ничего не найдено" in client.get("/search", query_string={"q": "Смирнов"}).text
