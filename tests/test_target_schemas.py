import unittest

from pydantic import ValidationError

from app.schemas import TargetCreate, TargetUpdate


VALID_TARGET = {"name": "example", "url": "https://example.org"}
BOUNDARIES = {
    "name": (("", "string_too_short"), ("a", None), ("a" * 200, None), ("a" * 201, "string_too_long")),
    "interval_sec": ((4, "greater_than_equal"), (5, None), (3600, None), (3601, "less_than_equal")),
    "timeout_ms": ((199, "greater_than_equal"), (200, None), (30000, None), (30001, "less_than_equal")),
}


class TargetSchemaTest(unittest.TestCase):
    def test_create_defaults(self):
        created = TargetCreate(**VALID_TARGET)

        self.assertEqual(created.interval_sec, 30)
        self.assertEqual(created.timeout_ms, 3000)
        self.assertTrue(created.enabled)

    def test_create_requires_name_and_url(self):
        with self.assertRaises(ValidationError) as error:
            TargetCreate()

        self.assertEqual({issue["loc"] for issue in error.exception.errors()}, {("name",), ("url",)})

    def test_update_distinguishes_omitted_fields_from_null(self):
        explicit_nulls = {"name": None, "url": None, "interval_sec": None, "timeout_ms": None, "enabled": None}

        self.assertEqual(TargetUpdate().model_dump(exclude_unset=True), {})
        self.assertEqual(TargetUpdate(**explicit_nulls).model_dump(exclude_unset=True), explicit_nulls)

    def test_create_and_update_agree_on_validation_boundaries(self):
        for model in (TargetCreate, TargetUpdate):
            initial_values = VALID_TARGET if model is TargetCreate else {}
            for field, cases in BOUNDARIES.items():
                for value, violation in cases:
                    with self.subTest(model=model.__name__, field=field, value=value):
                        data = {**initial_values, field: value}
                        if violation is None:
                            self.assertEqual(getattr(model(**data), field), value)
                        else:
                            with self.assertRaises(ValidationError) as error:
                                model(**data)
                            issue = error.exception.errors()[0]
                            self.assertEqual(issue["loc"], (field,))
                            self.assertEqual(issue["type"], violation)
