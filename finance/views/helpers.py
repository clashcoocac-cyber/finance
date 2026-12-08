from datetime import datetime
from decimal import Decimal

from django.db.models import Sum
from finance.models import Transaction, Stat, StatTypes

CURRENCIES = ('uzs', 'usd', 'rub', 'eur')


def date_param(value, default):
    """`value` if it is a valid YYYY-MM-DD string, else `default`.
    Query-string dates come from users; a bad one must fall back, not 500."""
    try:
        datetime.strptime((value or '').strip(), '%Y-%m-%d')
    except ValueError:
        return default
    return value.strip()


def preserve_filters(request, base_url):
    """Redirect back to base_url keeping the query string the page was
    showing when its form was submitted. POST handlers read `current_qs`
    (a hidden field carrying `request.GET.urlencode` from the filtered
    page) instead of `request.META['QUERY_STRING']`, because that reflects
    the POST target's own (empty) querystring, not the page the user saw.
    """
    qs = request.POST.get('current_qs', '')
    return f"{base_url}?{qs}" if qs else base_url


def _aggregate(qs):
    result = qs.aggregate(
        total_usd=Sum('amount_usd'), total_uzs=Sum('amount_uzs'),
        total_rub=Sum('amount_rub'), total_eur=Sum('amount_eur'),
    )
    return {k: v if v is not None else Decimal('0') for k, v in result.items()}


def _combine(first, second, sign=1):
    """first + sign * second, currency by currency."""
    return {f'total_{cur}': first[f'total_{cur}'] + sign * second[f'total_{cur}'] for cur in CURRENCIES}


def _totals_for(is_closed, date_from=None, date_to=None, payment_types=('cash',)):
    qs = Transaction.objects.filter(report__is_closed=is_closed, payment_type__in=payment_types)
    if date_from:
        qs = qs.filter(date__date__gte=date_from)
    if date_to:
        qs = qs.filter(date__date__lte=date_to)

    income = _aggregate(qs.filter(type='income'))
    expense = _aggregate(qs.filter(type='expense'))
    return {'income': income, 'expense': expense, 'diff': _combine(income, expense, -1)}


def _correction(stat_type, date_from=None, date_to=None):
    """Sum of the manual corrections of the months the period touches. The
    balance correction has no month and applies to any period."""
    stats = Stat.objects.filter(type=stat_type)
    if stat_type == StatTypes.BALANCE:
        stats = stats.filter(month__isnull=True)
    else:
        stats = stats.filter(month__isnull=False)
        if date_from:
            stats = stats.filter(month__gte=date_from.replace(day=1))
        if date_to:
            stats = stats.filter(month__lte=date_to)
    result = stats.aggregate(**{f'total_{cur}': Sum(f'default_{cur}') for cur in CURRENCIES})
    return {k: v if v is not None else Decimal('0') for k, v in result.items()}


def confirmed_totals(date_from=None, date_to=None, payment_types=('cash',)):
    """Confirmed money with the manual corrections applied. `income` and
    `expense` cover the period; `diff` is the balance at the end of it,
    including everything carried over from earlier months. Corrections are
    made to cash, so they only apply when cash is part of the selection."""
    period = _totals_for(True, date_from, date_to, payment_types)
    balance = _totals_for(True, None, date_to, payment_types)['diff']
    income, expense = period['income'], period['expense']
    if 'cash' in payment_types:
        income = _combine(income, _correction(StatTypes.INCOME, date_from, date_to), -1)
        expense = _combine(expense, _correction(StatTypes.EXPENSE, date_from, date_to), -1)
        balance = _combine(balance, _correction(StatTypes.INCOME, date_to=date_to), -1)
        balance = _combine(balance, _correction(StatTypes.EXPENSE, date_to=date_to))
        balance = _combine(balance, _correction(StatTypes.BALANCE), -1)
    return {'income': income, 'expense': expense, 'diff': balance}


def compute_money_stats(date_from=None, date_to=None, payment_types=('cash',)):
    """Money figures for the period. Pending totals are always live with no
    correction — there's nothing to manually fix on money that hasn't been
    confirmed yet. Like the confirmed one, the pending balance runs from the
    very beginning, so older unconfirmed money doesn't drop out of it."""
    confirmed = confirmed_totals(date_from, date_to, payment_types)
    pending = _totals_for(False, date_from, date_to, payment_types)
    pending['diff'] = _totals_for(False, None, date_to, payment_types)['diff']

    # Confirmed + pending combined, so the headline figure reflects every
    # recorded amount regardless of confirmation state.
    combined = {key: _combine(confirmed[key], pending[key]) for key in ('income', 'expense', 'diff')}

    # Balance at the start of the period: what the cards must add up from.
    opening = {
        name: _combine(figures['diff'], _combine(figures['income'], figures['expense'], -1), -1)
        for name, figures in (('confirmed', confirmed), ('combined', combined))
    }

    return {
        'confirmed': {key: Stat(type=key, **values) for key, values in confirmed.items()},
        'pending': pending,
        'combined': combined,
        'opening': opening,
    }
