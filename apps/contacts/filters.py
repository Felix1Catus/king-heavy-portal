"""Finding contacts: the search box, the saved filter and who a group holds."""

import re

import django_filters
from django.db.models import Exists, OuterRef, Q

from apps.core import normalize

from .models import Contact, ContactMethod


def search(queryset, term):
    """Contacts whose name or company resembles `term` (pg_trgm), or whose phone or email has it."""
    term = term.strip()
    if not term:
        return queryset
    found = Q(methods__value__icontains=term)
    digits = re.sub(r"\D", "", term)
    if len(digits) >= 4 and re.fullmatch(r"[\d\s()+.\-]+", term):  # part of a phone number
        found |= Q(methods__kind=ContactMethod.Kind.PHONE, methods__value__contains=digits)
        if number := normalize.phone(term):
            found |= Q(methods__value=number.e164)
    names = Q()
    for word in term.split():
        names &= (
            Q(first_name__icontains=word)
            | Q(last_name__icontains=word)
            | Q(company__icontains=word)
            | Q(first_name__trigram_similar=word)
            | Q(last_name__trigram_similar=word)
            | Q(company__trigram_word_similar=word)
        )
    return queryset.filter(pk__in=Contact.objects.filter(found | names).values("pk"))


class ContactFilter(django_filters.FilterSet):
    q = django_filters.CharFilter(method="by_search", label="Search")
    source = django_filters.ChoiceFilter(choices=Contact.Source.choices)
    tag = django_filters.CharFilter(method="by_tag")
    created_after = django_filters.DateFilter(field_name="created_at", lookup_expr="date__gte")
    created_before = django_filters.DateFilter(field_name="created_at", lookup_expr="date__lte")
    has_phone = django_filters.BooleanFilter(method="by_kind")
    has_email = django_filters.BooleanFilter(method="by_kind")

    class Meta:
        model = Contact
        fields = []

    def by_search(self, queryset, name, value):
        return search(queryset, value)

    def by_tag(self, queryset, name, value):
        return queryset.filter(pk__in=Contact.objects.filter(tags__name__iexact=value).values("pk"))

    def by_kind(self, queryset, name, value):
        kind = name.removeprefix("has_")
        has = Exists(ContactMethod.objects.filter(contact=OuterRef("pk"), kind=kind))
        return queryset.filter(has if value else ~has)


class UnknownFilter(ValueError):
    pass


def filtered(params, queryset):
    """`queryset` narrowed by a saved filter. Raises UnknownFilter rather than widen it.

    A FilterSet skips a name it does not know and a value it cannot read, which would turn a
    mistyped filter into "everyone".
    """
    filterset = ContactFilter(params, queryset=queryset)
    if set(params) - set(filterset.filters) or not filterset.is_valid():
        raise UnknownFilter("The saved filter has a name or a value the portal does not know.")
    if any(filterset.form.cleaned_data[name] in (None, "") for name in params):
        raise UnknownFilter("The saved filter has a value the portal cannot read.")
    return filterset.qs


def group_contacts(group):
    """A group's named members, plus whoever its saved filter matches."""
    everyone = Contact.objects.filter(merged_into=None)
    chosen = Q(pk__in=group.members.values("pk"))
    params = {name: v for name, v in group.filter_params.items() if v not in (None, "")}
    if params:  # no filter adds nobody, not everybody
        chosen |= Q(pk__in=filtered(params, everyone).values("pk"))
    return everyone.filter(chosen)
