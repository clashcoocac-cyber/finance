"""Balance carry-over between months and the boss's manual stat correction."""
import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import DailyReport, Stat, StatTypes, Transaction, User

OCT = {'from': '2026-10-01', 'to': '2026-10-31'}
NOV = {'from': '2026-11-01', 'to': '2026-11-30'}


class BalanceTestBase(TestCase):
    def setUp(self):
        self.boss = User.objects.create_user('boss', password='x', role='boss')
        self.cashier = User.objects.create_user('cashier', password='x', role='cashier')
        self.client.force_login(self.boss)

    def tx(self, day, amount, type='income', closed=True, payment_type='cash'):
        date = dt.date.fromisoformat(day)
        report = DailyReport.objects.create(
            type=type, date=date, operator=self.cashier, is_closed=closed)
        Transaction.objects.create(
            type=type, amount_uzs=Decimal(amount), payment_type=payment_type,
            operator=self.cashier, report=report, counterparty='x', description='',
            date=timezone.make_aware(dt.datetime.combine(date, dt.time(12))))

    def stats(self, period, url='boss_dashboard', key='stats'):
        return self.client.get(reverse(url), period).context[key]

    def shown(self, period):
        """(income, expense, balance) in so'm as the boss sees them."""
        confirmed = self.stats(period)['confirmed']
        return tuple(confirmed[k].total_uzs for k in ('income', 'expense', 'diff'))

    def save(self, stat_type, value, period):
        return self.client.post(
            reverse('change_stat'),
            {'stat_type': stat_type, 'total_uzs': str(value), **period})


class CarryOverTests(BalanceTestBase):
    def setUp(self):
        super().setUp()
        self.tx('2026-10-05', 1000)
        self.tx('2026-10-06', 300, type='expense')
        self.tx('2026-11-07', 50)

    def test_previous_month_balance_is_carried_into_the_next(self):
        self.assertEqual(self.shown(NOV), (50, 0, 750))

    def test_later_months_do_not_leak_backwards(self):
        self.assertEqual(self.shown(OCT), (1000, 300, 700))

    def test_empty_month_keeps_the_balance(self):
        self.assertEqual(self.shown({'from': '2026-12-01', 'to': '2026-12-08'}), (0, 0, 750))

    def test_opening_balance_is_reported(self):
        self.assertEqual(self.stats(NOV)['opening']['confirmed']['total_uzs'], 700)

    def test_existing_balance_correction_is_carried_too(self):
        Stat.objects.create(type=StatTypes.BALANCE, default_uzs=Decimal('-100'))
        self.assertEqual(self.shown(NOV)[2], 850)

    def test_unconfirmed_money_from_earlier_months_stays_in_pending_balance(self):
        self.tx('2026-10-09', 40, type='expense', closed=False)
        pending = self.stats(NOV)['pending']
        self.assertEqual(pending['expense']['total_uzs'], 0)
        self.assertEqual(pending['diff']['total_uzs'], -40)

    def test_cashier_dashboard_carries_the_balance(self):
        self.tx('2026-10-09', 40, type='expense', closed=False)
        self.client.force_login(self.cashier)
        stats = self.stats(NOV, url='cashier_dashboard')
        self.assertEqual(stats['combined']['diff']['total_uzs'], 710)
        self.assertEqual(stats['opening']['combined']['total_uzs'], 660)

    def test_finance_page_carries_both_balances(self):
        self.tx('2026-10-10', 500, payment_type='bank')
        Stat.objects.create(type=StatTypes.BALANCE, default_uzs=Decimal('-100'))
        noncash = self.stats(NOV, url='finance_page', key='noncash_stats')
        everything = self.stats(NOV, url='finance_page', key='all_stats')
        self.assertEqual(noncash['combined']['diff']['total_uzs'], 500)
        # corrected cash balance (850) + non-cash (500)
        self.assertEqual(everything['combined']['diff']['total_uzs'], 1350)

    def test_balance_cards_show_the_opening_balance(self):
        response = self.client.get(reverse('boss_dashboard'), NOV)
        self.assertContains(response, 'Davr boshiga')


class CorrectionTests(BalanceTestBase):
    def setUp(self):
        super().setUp()
        self.tx('2026-10-05', 5000)
        self.tx('2026-11-05', 1000)
        self.tx('2026-11-06', 300, type='expense')

    def test_saving_unchanged_values_changes_nothing(self):
        for _ in range(2):
            for stat_type, value in (('income', 1000), ('expense', 300), ('diff', 5700)):
                self.save(stat_type, value, NOV)
        self.assertEqual(self.shown(NOV), (1000, 300, 5700))
        self.assertEqual(self.shown(OCT), (5000, 0, 5000))

    def test_income_correction_stays_in_its_month_and_moves_the_balance(self):
        self.save('income', 900, NOV)
        self.assertEqual(self.shown(NOV), (900, 300, 5600))
        self.assertEqual(self.shown(OCT), (5000, 0, 5000))

    def test_past_month_correction_is_carried_forward(self):
        self.save('expense', 200, OCT)
        self.assertEqual(self.shown(OCT), (5000, 200, 4800))
        self.assertEqual(self.shown(NOV), (1000, 300, 5500))

    def test_balance_correction_is_exact_for_the_viewed_month(self):
        self.save('diff', 4000, OCT)
        self.assertEqual(self.shown(OCT)[2], 4000)
        self.assertEqual(self.shown(NOV)[2], 4700)

    def test_income_cannot_be_corrected_over_several_months(self):
        self.save('income', 1, {'from': '2026-10-01', 'to': '2026-11-30'})
        self.assertFalse(Stat.objects.exists())

    def test_redirect_keeps_the_month_being_viewed(self):
        response = self.save('income', 900, {**NOV, 'current_qs': 'from=2026-11-01&to=2026-11-30'})
        self.assertEqual(
            response.url, reverse('boss_dashboard') + '?from=2026-11-01&to=2026-11-30')

    def test_form_submits_the_period_and_accepts_cents(self):
        response = self.client.get(reverse('boss_dashboard'), NOV)
        self.assertContains(response, 'name="from" value="2026-11-01"')
        self.assertContains(response, 'name="to" value="2026-11-30"')
        self.assertContains(response, 'step="0.01"', count=4)
