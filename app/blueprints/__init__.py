from . import admin, auth, equipment, patients, plans, public


def register_blueprints(app):
    for blueprint in (public.bp, auth.bp, patients.bp, plans.bp, equipment.bp, admin.bp):
        app.register_blueprint(blueprint)
