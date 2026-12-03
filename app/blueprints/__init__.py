from . import admin, auth, equipment, patients, plans


def register_blueprints(app):
    for blueprint in (auth.bp, patients.bp, plans.bp, equipment.bp, admin.bp):
        app.register_blueprint(blueprint)
