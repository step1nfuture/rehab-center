from sqlalchemy import text

from app import create_app, db


def test_home_page_and_blueprints():
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
    })

    response = app.test_client().get("/")

    assert response.status_code == 200
    assert "Центр реабилитации" in response.get_data(as_text=True)
    assert set(app.blueprints) == {"auth", "patients", "plans", "equipment", "admin", "public"}


def test_database_error_hides_values_in_response_and_log(caplog):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    private_value = "synthetic confidential value"

    @app.get("/test-database-error")
    def fail():
        db.session.execute(text("SELECT :value FROM missing_table"), {"value": private_value})

    with app.app_context():
        assert db.engine.hide_parameters
    response = app.test_client().get("/test-database-error")
    assert response.status_code == 500
    assert "Внутренняя ошибка сервера." in response.get_data(as_text=True)
    assert "Ошибка БД" in caplog.text
    for internal in (private_value, "missing_table", "SELECT"):
        assert internal not in caplog.text
        assert internal not in response.get_data(as_text=True)
