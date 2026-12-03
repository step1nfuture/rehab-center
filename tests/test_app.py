from app import create_app


def test_home_page_and_blueprints():
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
    })

    response = app.test_client().get("/")

    assert response.status_code == 200
    assert "Центр реабилитации" in response.get_data(as_text=True)
    assert set(app.blueprints) == {"auth", "patients", "plans", "equipment", "admin"}
