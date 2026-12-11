"""Register injected Jinja filters and globals for one Flask application."""


def configure_template_environment(application, *, filters, globals):
    application.jinja_env.filters.update(filters)
    application.jinja_env.globals.update(globals)
