"""What Detective Leads uses of pydantic 2, on top of pydantic 1, which can be
installed as plain Python.

For the portable Windows folder only (build-portable.sh). Windows' Smart App
Control stops compiled files nobody signed, and pydantic 2 needs one.
``install()`` must run before sellbird is imported.
"""

import json
from types import SimpleNamespace


def install() -> None:
    import pydantic
    from pydantic import error_wrappers, parse_obj_as, validator
    from pydantic.main import BaseModel as Old

    def plain(function):
        return getattr(function, "__func__", function)      # under @classmethod

    def field_validator(*names, mode="after"):
        def mark(function):
            function = plain(function)
            takes_info = function.__code__.co_argcount > 2

            def run(cls, value, values, field):
                info = SimpleNamespace(field_name=field.name, data=values)
                return function(cls, value, info) if takes_info else function(cls, value)
            run.__name__ = run.__qualname__ = function.__qualname__
            return validator(*names, pre=mode == "before", allow_reuse=True)(run)
        return mark

    def model_validator(*, mode):
        if mode != "after":
            raise NotImplementedError(f"model_validator mode {mode}")

        def mark(function):
            function._after_model = True
            return function
        return mark

    class Fields:
        def __get__(self, _, cls):
            return cls.__fields__

    class BaseModel(Old):
        def __init__(self, **said):
            super().__init__(**said)
            for name in dir(type(self)):
                if name != "model_fields" and getattr(getattr(type(self), name, None), "_after_model", False):
                    try:
                        getattr(self, name)()
                    except (ValueError, AssertionError) as e:
                        if isinstance(e, pydantic.ValidationError):
                            raise
                        raise pydantic.ValidationError([error_wrappers.ErrorWrapper(e, loc="__root__")], type(self)) from None

        def model_dump(self, *, mode="python", **how):
            return json.loads(self.json(**how)) if mode == "json" else self.dict(**how)

        def model_dump_json(self, **how):
            return self.json(**how)

        def model_copy(self, *, update=None, deep=False):
            return self.copy(update=update, deep=deep)

        @property
        def model_fields_set(self):
            return self.__fields_set__

        @classmethod
        def model_validate(cls, said):
            return cls.parse_obj(said)

    type.__setattr__(BaseModel, "model_fields", Fields())

    class TypeAdapter:
        def __init__(self, kind):
            self.kind = kind

        def validate_python(self, value):
            return parse_obj_as(self.kind, value)

    for name, thing in {"BaseModel": BaseModel, "field_validator": field_validator, "model_validator": model_validator,
                        "TypeAdapter": TypeAdapter}.items():
        setattr(pydantic, name, thing)
