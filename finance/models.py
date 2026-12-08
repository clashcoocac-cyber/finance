from decimal import Decimal

from django.db import models
from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    ROLES = [
        ('boss', 'Rahbar'),
        ('cashier', 'Bosh kassir'),
        ('operator', 'Operator')
    ]
    role = models.CharField(max_length=20, choices=ROLES)
    company = models.ForeignKey('Company', on_delete=models.CASCADE, null=True)
    created = models.DateField(auto_now_add=True)

    @property
    def is_boss(self):
        # A superuser created via createsuperuser has no role set; treat it as boss
        # so it never gets locked out of its own admin screens.
        return self.role == 'boss' or self.is_superuser

    @property
    def is_cashier(self):
        return self.role == 'cashier'

    @property
    def is_operator(self):
        return self.role == 'operator'


class Company(models.Model):
    name = models.CharField(max_length=255)


class Category(models.Model):
    GROUPS = [('income', 'Kirim'), ('expense', 'Chiqim'), ('xarajat', 'Xarajat')]

    name = models.CharField(max_length=100, unique=True)
    group = models.CharField(max_length=10, choices=GROUPS)
    is_active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Counterparty(models.Model):
    GROUPS = [('person', 'Shaxs'), ('income', 'Kirim turi')]

    name = models.CharField(max_length=255)
    group = models.CharField(max_length=10, choices=GROUPS, default='person')
    is_active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'counterparties'
        # A name is unique inside its own pool only: "Almashdi" can be both an
        # income category and a real person without the two colliding.
        constraints = [
            models.UniqueConstraint(fields=['name', 'group'], name='unique_counterparty_name_per_group'),
        ]

    def __str__(self):
        return self.name


CLICKS = [
    ('click1', 'SFB'),
    ('click2', 'OPT')
]

class Transaction(models.Model):
    TYPES = [
        ('income', 'Kirim'),
        ('expense', 'Chiqim')
    ]
    PAYMENT_TYPES = [
        ('click', 'Click'),
        ('cash', 'Naqd'),
        ('terminal', 'Terminal'),
        ('bank', 'Bank'),
    ]

    date = models.DateTimeField(null=True, blank=True)
    type = models.CharField(max_length=10, choices=TYPES)
    click = models.CharField(max_length=255, choices=CLICKS, null=True, blank=True)
    amount_usd = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    amount_uzs = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    amount_rub = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    amount_eur = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    payment_type = models.CharField(max_length=10, choices=PAYMENT_TYPES)
    description = models.TextField()
    operator = models.ForeignKey(User, on_delete=models.CASCADE)
    counterparty = models.CharField(max_length=255)
    report = models.ForeignKey('DailyReport', on_delete=models.CASCADE, null=True, blank=True)
    comment = models.TextField(null=True, blank=True)



class DailyReport(models.Model):
    TYPES = [
        ('income', 'Kirim'),
        ('expense', 'Chiqim'),
        ('xarajat', 'Xarajat'),
    ]
    type = models.CharField(max_length=10, choices=TYPES)
    date = models.DateField()
    operator = models.ForeignKey(User, on_delete=models.CASCADE)
    operator_shift = models.IntegerField(null=True, blank=True)
    category = models.CharField(max_length=100)
    desc = models.TextField(null=True, blank=True)

    total_uzs = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    total_usd = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    total_rub = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    total_eur = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)

    uzs_detail = models.JSONField(null=True, blank=True)
    usd_detail = models.JSONField(null=True, blank=True)
    rub_detail = models.JSONField(null=True, blank=True)
    eur_detail = models.JSONField(null=True, blank=True)

    is_closed = models.BooleanField(default=False)
    comment = models.TextField(null=True, blank=True)


from django.db.models.signals import pre_save, post_save, post_delete
from django.dispatch import receiver
from django.db.models import Sum


def _recalc_report(report_id):
    if not report_id:
        return
    try:
        report = DailyReport.objects.get(pk=report_id)
    except DailyReport.DoesNotExist:
        return

    qs = Transaction.objects.filter(report=report)
    report.total_uzs = qs.aggregate(_sum=Sum('amount_uzs'))['_sum'] or 0
    report.total_usd = qs.aggregate(_sum=Sum('amount_usd'))['_sum'] or 0
    report.total_rub = qs.aggregate(_sum=Sum('amount_rub'))['_sum'] or 0
    report.total_eur = qs.aggregate(_sum=Sum('amount_eur'))['_sum'] or 0

    # Details: totals grouped by payment type / click key for each currency
    if qs.exists():
        uzs = {}
        usd = {}
        rub = {}
        eur = {}

        for tr in qs:
            key = tr.click if tr.payment_type == 'click' else tr.payment_type
            # accumulate as Decimal (float + Decimal raises TypeError), store as
            # float for JSON
            uzs[key] = uzs.get(key, Decimal('0')) + (tr.amount_uzs or 0)
            usd[key] = usd.get(key, Decimal('0')) + (tr.amount_usd or 0)
            rub[key] = rub.get(key, Decimal('0')) + (tr.amount_rub or 0)
            eur[key] = eur.get(key, Decimal('0')) + (tr.amount_eur or 0)

        report.uzs_detail = {k: float(v) for k, v in uzs.items()}
        report.usd_detail = {k: float(v) for k, v in usd.items()}
        report.rub_detail = {k: float(v) for k, v in rub.items()}
        report.eur_detail = {k: float(v) for k, v in eur.items()}
    else:
        report.uzs_detail = None
        report.usd_detail = None
        report.rub_detail = None
        report.eur_detail = None

    report.save()


@receiver(pre_save, sender=Transaction)
def _transaction_pre_save(sender, instance, **kwargs):
    if instance.pk:
        try:
            prev = Transaction.objects.get(pk=instance.pk)
            instance._previous_report_id = prev.report_id
        except Transaction.DoesNotExist:
            instance._previous_report_id = None
    else:
        instance._previous_report_id = None


@receiver(post_save, sender=Transaction)
def _transaction_post_save(sender, instance, **kwargs):
    old_id = getattr(instance, '_previous_report_id', None)
    new_id = instance.report_id
    if old_id and old_id != new_id:
        _recalc_report(old_id)
    if new_id:
        _recalc_report(new_id)


@receiver(post_delete, sender=Transaction)
def _transaction_post_delete(sender, instance, **kwargs):
    if instance.report_id:
        _recalc_report(instance.report_id)

class StatTypes(models.TextChoices):
    INCOME = 'income', 'Kirim'
    EXPENSE = 'expense', 'Chiqim'
    BALANCE = 'diff', 'Qoldiq'

class Stat(models.Model):
    """The boss's manual correction; `default_*` is subtracted from the real total.

    Income and expense corrections belong to one `month` (its first day). The
    balance correction has no month: the balance runs on from month to month,
    so one correction shifts all of it.
    """
    type = models.CharField(max_length=10, choices=StatTypes.choices)
    month = models.DateField(null=True, blank=True)

    total_uzs = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    total_usd = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    total_rub = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    total_eur = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    default_uzs = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    default_usd = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    default_rub = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    default_eur = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['type', 'month'], name='unique_stat_per_type_and_month'),
        ]
