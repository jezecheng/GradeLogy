"""Small registration adapter used while routes migrate to domain blueprints."""
from flask import Request


class GradeLogyRequest(Request):
    """Allow an endpoint-specific upload limit without widening the global limit."""

    @property
    def max_content_length(self):
        limit = getattr(self, "_gradelogy_max_content_length", None)
        return limit if limit is not None else super().max_content_length

    @max_content_length.setter
    def max_content_length(self, value):
        self._gradelogy_max_content_length = value


class AppRoutes:
    """Collect route and Flask hook declarations for one app assembly."""

    def __init__(self):
        self._items = []

    def route(self, rule, **options):
        def decorator(fn):
            self._items.append(("route", (rule,), options, fn))
            return fn
        return decorator

    def before_request(self, fn):
        self._items.append(("before_request", (), {}, fn))
        return fn

    def after_request(self, fn):
        self._items.append(("after_request", (), {}, fn))
        return fn

    def errorhandler(self, code):
        def decorator(fn):
            self._items.append(("errorhandler", (code,), {}, fn))
            return fn
        return decorator

    def context_processor(self, fn):
        self._items.append(("context_processor", (), {}, fn))
        return fn

    def template_filter(self, name):
        def decorator(fn):
            self._items.append(("template_filter", (name,), {}, fn))
            return fn
        return decorator

    def apply(self, app, *, skip_route=None, wrap_route=None):
        """Apply declarations while keeping endpoint policy in the composition root."""
        for kind, args, options, fn in self._items:
            if kind == "route":
                if skip_route and skip_route(fn):
                    continue
                view = wrap_route(fn) if wrap_route else fn
                app.add_url_rule(args[0], endpoint=fn.__name__, view_func=view, **options)
            elif kind == "before_request":
                app.before_request(fn)
            elif kind == "after_request":
                app.after_request(fn)
            elif kind == "errorhandler":
                app.register_error_handler(args[0], fn)
            elif kind == "context_processor":
                app.context_processor(fn)
            elif kind == "template_filter":
                app.template_filter(args[0])(fn)
