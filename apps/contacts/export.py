"""The CSV a Manager or Admin downloads."""

import re

from import_export import fields, resources

from .models import Contact, ContactMethod

# A spreadsheet runs a cell that starts with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_E164 = re.compile(r"\+[1-9]\d{7,14}")


def safe_cell(value):
    if (
        isinstance(value, str)
        and value.startswith(_FORMULA_STARTS)
        and not _PLAIN_E164.fullmatch(value)
    ):
        return "'" + value
    return value


class ContactResource(resources.ModelResource):
    phone = fields.Field(column_name="phone")
    other_phones = fields.Field(column_name="other_phones")
    email = fields.Field(column_name="email")
    other_emails = fields.Field(column_name="other_emails")
    tags = fields.Field(column_name="tags")

    class Meta:
        model = Contact
        fields = export_order = (
            "first_name",
            "last_name",
            "company",
            "phone",
            "other_phones",
            "email",
            "other_emails",
            "tags",
            "source",
            "notes",
            "created_at",
        )

    def export_field(self, field, instance, **kwargs):
        return safe_cell(super().export_field(field, instance, **kwargs))

    def _values(self, contact, kind, primary):
        return ", ".join(
            method.value
            for method in contact.methods.all()
            if method.kind == kind and method.is_primary is primary
        )

    def dehydrate_phone(self, contact):
        return self._values(contact, ContactMethod.Kind.PHONE, True)

    def dehydrate_other_phones(self, contact):
        return self._values(contact, ContactMethod.Kind.PHONE, False)

    def dehydrate_email(self, contact):
        return self._values(contact, ContactMethod.Kind.EMAIL, True)

    def dehydrate_other_emails(self, contact):
        return self._values(contact, ContactMethod.Kind.EMAIL, False)

    def dehydrate_tags(self, contact):
        return ", ".join(sorted(tag.name for tag in contact.tags.all()))
