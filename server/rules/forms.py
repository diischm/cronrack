"""The host page's "Hide" form. The problem is named only by its fingerprint (hex), never by
agent text, so nothing an agent sent travels back through a form field."""

from django import forms

from rules.hiding import CHOICES
from rules.models import Suppression

# In key order on the page. The least lasting comes first: Enter in the note field submits
# the first key, and a mistaken snooze runs out by itself.
CHOICE_LABELS = {
    "snooze-1d": "Snooze 1 day",
    "snooze-7d": "Snooze 7 days",
    "expected": "This is expected",
}
NOTE_MAX = Suppression._meta.get_field("note").max_length


class HideForm(forms.Form):
    fingerprint = forms.RegexField(regex=r"\A[0-9a-f]{64}\Z", max_length=64)
    choice = forms.ChoiceField(choices=[(c, CHOICE_LABELS[c]) for c in CHOICES])
    note = forms.CharField(max_length=NOTE_MAX, required=False, strip=True)
