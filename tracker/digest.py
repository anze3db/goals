from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from itertools import groupby

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from tracker.models import Activity, Goal, GoalGroup
from tracker.progress import (
    WEEKDAY_NAMES,
    GoalProgress,
    compute_progress,
    format_number,
    headline,
    local_day,
    signed,
    with_unit,
    year_fraction,
)
from users.models import User

# Light theme colours, inlined into the email because most mail clients drop <style>
STATUS_COLORS = {"done": "#1F8A4C", "ahead": "#1D63C9", "pace": "#55595F", "behind": "#D9441F"}
STATUS_BACKGROUNDS = {"done": "#E4F3EA", "ahead": "#E3EDFB", "pace": "#EEEFF1", "behind": "#FBE7E1"}
STATUS_WORDS = {"done": "done", "ahead": "ahead", "pace": "on pace", "behind": "behind"}

BAR_HEIGHT = 36
NOTABLE_LIMIT = 8


def last_week(today: date | None = None) -> tuple[date, date]:
    """Monday to Sunday of the last full week before today."""
    today = today or timezone.localdate()
    end = today - timedelta(days=today.weekday() + 1)
    return end - timedelta(days=6), end


@dataclass
class DayBar:
    initial: str
    height: int
    color: str


@dataclass
class GoalWeek:
    progress: GoalProgress
    gained: str
    previous: str
    moved: bool
    previous_status: str | None
    days: list[DayBar]
    entries: int
    # For per-day targets, how many of the week's days reached it
    days_hit: int = 0

    @property
    def goal(self) -> Goal:
        return self.progress.goal

    @property
    def daily_target(self) -> bool:
        return self.goal.period == Goal.Period.DAY

    @property
    def status(self) -> str:
        if not self.daily_target:
            return self.progress.status
        # How Sunday went says little about a week of daily targets; judge the week instead
        if self.days_hit == 7:
            return "done"
        return "pace" if self.days_hit >= 4 else "behind"

    @property
    def color(self) -> str:
        return STATUS_COLORS[self.status]

    @property
    def background(self) -> str:
        return STATUS_BACKGROUNDS[self.status]

    @property
    def chip(self) -> str:
        if not self.daily_target:
            return self.progress.chip
        streak = self.progress.streak
        return f"{streak}-day streak" if streak > 1 else f"Hit {self.days_hit} of 7"

    @property
    def big_number(self) -> str:
        return str(self.days_hit) if self.daily_target else self.progress.current_label

    @property
    def big_suffix(self) -> str:
        if self.daily_target:
            return "/ 7 days hit"
        p = self.progress
        suffix = with_unit(f"/ {p.target_label}", p.goal.unit)
        return f"{suffix} {p.period_now}" if p.is_recurring else suffix

    @property
    def status_changed(self) -> bool:
        return self.previous_status is not None and self.previous_status != self.progress.status

    @property
    def change_label(self) -> str:
        if not self.previous_status:
            return ""
        return f"{STATUS_WORDS[self.previous_status]} → {STATUS_WORDS[self.progress.status]}"

    @property
    def percent(self) -> int:
        if self.daily_target:
            return round(self.days_hit / 7 * 100)
        return round(self.progress.percent)

    @property
    def pace_percent(self) -> int:
        """Where an even pace would be by now, for yearly goals."""
        p = self.progress
        span = p.goal.target - p.baseline
        if p.is_recurring or p.done or span <= 0:
            return 0
        return max(0, min(100, round((p.expected - p.baseline) / span * 100)))

    @property
    def bar_rest(self) -> int:
        return 100 - self.percent

    @property
    def summary(self) -> str:
        p = self.progress
        unit = p.goal.unit
        if p.is_recurring:
            return f"Hit {p.hit_count} of {p.elapsed_count} {p.period_plural} · best streak {p.best_streak}"
        if p.done:
            return f"Reached on {p.completed_on:%-d %B}"
        return f"On track for {with_unit(p.projected_label, unit)} by 31 Dec"


@dataclass
class DigestSection:
    group: GoalGroup | None
    goals: list[GoalWeek]


@dataclass
class Notable:
    day: str
    title: str
    url: str
    goal_name: str
    value: str


@dataclass
class Digest:
    user: User
    start: date
    end: date
    headline: str
    year_percent: int
    sections: list[DigestSection]
    notable: list[Notable]
    activity_count: int
    active_days: int
    moved_count: int
    done_this_week: list[GoalWeek] = field(default_factory=list)

    @property
    def goal_count(self) -> int:
        return sum(len(section.goals) for section in self.sections)

    @property
    def week_number(self) -> int:
        return self.start.isocalendar().week

    @property
    def range_label(self) -> str:
        if self.start.month == self.end.month:
            return f"{self.start.day}–{self.end:%-d %B %Y}"
        return f"{self.start:%-d %b} – {self.end:%-d %b %Y}"

    @property
    def subject(self) -> str:
        return f"Your week in goals: {self.headline.split('.')[0].lower()} · {self.range_label}"


def _in_week(activities: list[Activity], start: date, end: date) -> list[Activity]:
    return [a for a in activities if start <= local_day(a) <= end]


def _goal_week(goal: Goal, start: date, end: date) -> GoalWeek:
    activities = [a for a in goal.activities() if local_day(a) <= end]
    progress = compute_progress(goal, activities, end)
    before = [a for a in activities if local_day(a) < start]
    previous_status = None
    if start > date(goal.year, 1, 1) and goal.period != Goal.Period.DAY:
        previous_status = compute_progress(goal, before, start - timedelta(days=1)).status

    days = [start + timedelta(days=i) for i in range(7)]
    prior_days = [start - timedelta(days=7 - i) for i in range(7)]
    if goal.aggregation == Goal.Aggregation.LATEST:
        # A reading like followers: the week is how far it moved
        def reading(by: date) -> float | None:
            readings = [value for day, value in progress.points if day <= by]
            return readings[-1] if readings else None

        now, then, earlier = reading(end), reading(start - timedelta(days=1)), reading(start - timedelta(days=8))
        week = (now - then) if now is not None and then is not None else 0.0
        prior = (then - earlier) if then is not None and earlier is not None else 0.0
        per_day = {}
        last = then
        for day in days:
            value = progress.daily.get(day)
            if value is not None:
                per_day[day] = max(0.0, value - last) if last is not None else 0.0
                last = value
    else:
        week = sum(progress.daily.get(day, 0) for day in days)
        prior = sum(progress.daily.get(day, 0) for day in prior_days)
        per_day = {day: progress.daily.get(day, 0) for day in days}

    peak = max([*per_day.values(), goal.target if goal.period == Goal.Period.DAY else 0]) or 1
    hit_daily = goal.period == Goal.Period.DAY
    bars = []
    for day in days:
        value = per_day.get(day, 0)
        if value > 0:
            colour = STATUS_COLORS["done"] if hit_daily and value >= goal.target else STATUS_COLORS[progress.status]
            bars.append(DayBar(WEEKDAY_NAMES[day.weekday()][0], max(3, round(value / peak * BAR_HEIGHT)), colour))
        else:
            bars.append(DayBar(WEEKDAY_NAMES[day.weekday()][0], 2, "#D5D7DB"))

    return GoalWeek(
        progress=progress,
        gained=with_unit(signed(week), goal.unit),
        previous=with_unit(signed(prior), goal.unit),
        moved=week != 0,
        previous_status=previous_status,
        days=bars,
        entries=len(_in_week(activities, start, end)),
        days_hit=sum(1 for day in days if progress.daily.get(day, 0) >= goal.target),
    )


def build_digest(user: User, today: date | None = None) -> Digest:
    start, end = last_week(today)
    goals = list(Goal.objects.filter(user=user, year=end.year).select_related("source", "group"))
    weeks = [_goal_week(goal, start, end) for goal in goals]
    sections = [DigestSection(group, list(items)) for group, items in groupby(weeks, key=lambda w: w.goal.group)]

    tracked = {(g.source_id, g.activity_type): g for g in goals if g.source_id}
    activities = list(
        Activity.objects.filter(user=user, occurred_at__date__gte=start - timedelta(days=1), occurred_at__date__lte=end + timedelta(days=1))
        .select_related("goal", "source")
        .order_by("occurred_at")
    )
    activities = _in_week(activities, start, end)
    notable = []
    for activity in activities:
        goal = activity.goal or tracked.get((activity.source_id, activity.type))
        if not activity.title or goal is None:
            continue
        counted = goal.aggregation == Goal.Aggregation.COUNT
        notable.append(
            Notable(
                day=f"{WEEKDAY_NAMES[local_day(activity).weekday()]} {local_day(activity).day}",
                title=activity.title,
                url=activity.url,
                goal_name=goal.name,
                value="" if counted else with_unit(format_number(activity.value), goal.unit),
            )
        )

    return Digest(
        user=user,
        start=start,
        end=end,
        headline=headline([replace(w.progress, status=w.status) for w in weeks], 0).removesuffix(" Nothing to log today."),
        year_percent=round(year_fraction(end.year, end) * 100),
        sections=sections,
        notable=notable[-NOTABLE_LIMIT:][::-1],
        activity_count=len(activities),
        active_days=len({local_day(a) for a in activities}),
        moved_count=sum(1 for w in weeks if w.moved),
        done_this_week=[w for w in weeks if w.progress.completed_on and start <= w.progress.completed_on <= end],
    )


def render_digest(digest: Digest) -> tuple[str, str]:
    context = {
        "d": digest,
        "site_url": settings.SITE_URL.rstrip("/"),
        "dashboard_path": reverse("index"),
        "settings_path": reverse("settings"),
    }
    return render_to_string("tracker/email/weekly.txt", context), render_to_string("tracker/email/weekly.html", context)


def send_digest(user: User, today: date | None = None) -> bool:
    """Email last week's digest. Skipped for users without an email address or goals this year."""
    if not user.email:
        return False
    digest = build_digest(user, today)
    if not digest.goal_count:
        return False
    text, html = render_digest(digest)
    message = EmailMultiAlternatives(digest.subject, text, settings.DEFAULT_FROM_EMAIL, [user.email])
    message.attach_alternative(html, "text/html")
    message.send()
    return True
