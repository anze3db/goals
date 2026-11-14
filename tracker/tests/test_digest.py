from datetime import date, timedelta
from typing import ClassVar
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

from tracker.digest import build_digest, last_week, send_digest
from tracker.models import Activity, Goal, GoalGroup, Source
from tracker.providers.base import midday
from tracker.tasks import send_weekly_emails
from users.models import User

MONDAY = date(2026, 11, 16)


class LastWeekTest(TestCase):
    def test_monday_reports_the_week_before(self):
        self.assertEqual(last_week(MONDAY), (date(2026, 11, 9), date(2026, 11, 15)))

    def test_sunday_reports_the_previous_full_week(self):
        self.assertEqual(last_week(date(2026, 11, 15)), (date(2026, 11, 2), date(2026, 11, 8)))


@override_settings(SITE_URL="https://goals.example.com")
class DigestTest(TestCase):
    user: ClassVar[User]
    strava: ClassVar[Source]
    run_goal: ClassVar[Goal]
    steps_goal: ClassVar[Goal]
    posts_goal: ClassVar[Goal]

    @classmethod
    def setUpTestData(cls):
        cls.user = baker.make(User, username="anze", first_name="Anže", email="anze@example.com", weekly_email=True)
        cls.strava = baker.make(Source, user=cls.user, kind="strava", name="Strava")
        hook = baker.make(Source, user=cls.user, kind="webhook", name="Apple Health")
        feed = baker.make(Source, user=cls.user, kind="feed", name="Blog")
        fitness = baker.make(GoalGroup, user=cls.user, name="Fitness")
        cls.run_goal = baker.make(
            Goal,
            user=cls.user,
            name="Run 1,000 km",
            year=2026,
            target=1000,
            unit="km",
            source=cls.strava,
            activity_type="run",
            group=fitness,
        )
        cls.steps_goal = baker.make(
            Goal,
            user=cls.user,
            name="10,000 steps a day",
            year=2026,
            target=10000,
            unit="steps",
            source=hook,
            activity_type="steps",
            period=Goal.Period.DAY,
            group=fitness,
        )
        cls.posts_goal = baker.make(
            Goal, user=cls.user, name="Publish 12 posts", year=2026, target=12, source=feed, activity_type="post", aggregation="count"
        )
        baker.make(Activity, user=cls.user, source=cls.strava, type="run", value=800, occurred_at=midday(date(2026, 10, 1)))
        baker.make(Activity, user=cls.user, source=cls.strava, type="run", value=20, occurred_at=midday(date(2026, 11, 3)))
        baker.make(
            Activity, user=cls.user, source=cls.strava, type="run", value=12.5, occurred_at=midday(date(2026, 11, 10)), title="Lunch run"
        )
        baker.make(
            Activity, user=cls.user, source=cls.strava, type="run", value=8, occurred_at=midday(date(2026, 11, 14)), title="Long run"
        )
        # Today's run is next week's news
        baker.make(Activity, user=cls.user, source=cls.strava, type="run", value=99, occurred_at=midday(MONDAY), title="Too new")
        for offset, steps in enumerate([12000, 9000, 11000, 10000, 3000, 15000, 10500]):
            baker.make(
                Activity,
                user=cls.user,
                source=hook,
                type="steps",
                value=steps,
                occurred_at=midday(date(2026, 11, 9) + timedelta(days=offset)),
            )
        baker.make(
            Activity,
            user=cls.user,
            source=feed,
            type="post",
            occurred_at=midday(date(2026, 11, 12)),
            title="A weekly email",
            url="https://blog.example.com/weekly",
        )

    def test_build_digest(self):
        digest = build_digest(self.user, MONDAY)
        self.assertEqual((digest.start, digest.end), (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertEqual(digest.week_number, 46)
        self.assertEqual(digest.range_label, "9–15 November 2026")
        self.assertEqual(digest.goal_count, 3)
        self.assertEqual(digest.activity_count, 10)
        self.assertEqual(digest.active_days, 7)
        self.assertEqual(digest.moved_count, 3)
        self.assertEqual(digest.year_percent, 87)
        self.assertEqual([section.group.name if section.group else None for section in digest.sections], [None, "Fitness"])

    def test_yearly_goal_week(self):
        week = next(w for section in build_digest(self.user, MONDAY).sections for w in section.goals if w.goal == self.run_goal)
        self.assertEqual(week.gained, "+20.5 km")
        self.assertEqual(week.previous, "+20 km")
        self.assertEqual(week.big_number, "840")
        self.assertEqual(week.big_suffix, "/ 1,000 km")
        self.assertEqual(week.entries, 2)
        self.assertEqual(week.status, "behind")
        self.assertGreater(week.pace_percent, week.percent)
        self.assertEqual(week.days[1].color, week.color)
        self.assertEqual(week.days[0].height, 2)

    def test_daily_target_is_judged_on_the_week(self):
        week = next(w for section in build_digest(self.user, MONDAY).sections for w in section.goals if w.goal == self.steps_goal)
        self.assertEqual(week.days_hit, 5)
        self.assertEqual(week.big_suffix, "/ 7 days hit")
        self.assertEqual(week.status, "pace")
        self.assertEqual(week.chip, "2-day streak")
        self.assertIsNone(week.previous_status)
        self.assertEqual(week.percent, 71)

    def test_notable_is_newest_first(self):
        notable = build_digest(self.user, MONDAY).notable
        self.assertEqual([n.title for n in notable], ["Long run", "A weekly email", "Lunch run"])
        self.assertEqual(notable[0].value, "8 km")
        self.assertEqual(notable[1].value, "")
        self.assertEqual(notable[1].day, "Thu 12")

    def test_send_digest(self):
        self.assertTrue(send_digest(self.user, MONDAY))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["anze@example.com"])
        self.assertIn("9–15 November 2026", message.subject)
        self.assertIn("Run 1,000 km", message.body)
        self.assertNotIn("Too new", message.body)
        html = message.alternatives[0][0]
        self.assertIn("Anže, here's your week", html)
        self.assertIn('href="https://blog.example.com/weekly"', html)
        self.assertIn("https://goals.example.com/settings/", html)

    def test_no_email_without_an_address_or_goals(self):
        self.assertFalse(send_digest(baker.make(User, email=""), MONDAY))
        self.assertFalse(send_digest(baker.make(User, email="x@example.com"), MONDAY))
        self.assertEqual(mail.outbox, [])

    def test_task_emails_subscribed_users(self):
        baker.make(User, email="off@example.com", weekly_email=False)
        with mock.patch("tracker.digest.timezone.localdate", return_value=MONDAY):
            self.assertEqual(send_weekly_emails(), 1)
        self.assertEqual([m.to for m in mail.outbox], [["anze@example.com"]])


class WeeklyEmailSettingsTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls):
        cls.user = baker.make(User, username="anze", email="")
        baker.make(Goal, user=cls.user, name="Read 20 books", target=20)

    def setUp(self):
        self.client.force_login(self.user)

    def test_turn_on(self):
        response = self.client.post(reverse("settings"), {"weekly_email": "on", "email": " anze@example.com "})
        self.assertRedirects(response, reverse("settings"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.weekly_email)
        self.assertEqual(self.user.email, "anze@example.com")

    def test_settings_page_links_the_preview(self):
        self.assertContains(self.client.get(reverse("settings")), reverse("weekly_email_preview"))

    def test_preview(self):
        response = self.client.get(reverse("weekly_email_preview"))
        self.assertContains(response, "Read 20 books")
        self.assertContains(response, "Open your dashboard")

    def test_send_now(self):
        response = self.client.post(reverse("weekly_email_send"), follow=True)
        self.assertContains(response, "Nothing sent")
        self.user.email = "anze@example.com"
        self.user.save()
        response = self.client.post(reverse("weekly_email_send"), follow=True)
        self.assertContains(response, "Sent last week")
        self.assertEqual(len(mail.outbox), 1)

    def test_preview_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("weekly_email_preview")).status_code, 302)


class ReadingDigestTest(TestCase):
    def test_followers_report_how_far_the_reading_moved(self):
        user = baker.make(User, email="anze@example.com")
        mastodon = baker.make(Source, user=user, kind="mastodon", name="Mastodon")
        goal = baker.make(
            Goal,
            user=user,
            name="1,000 followers",
            year=2026,
            target=1000,
            source=mastodon,
            activity_type="followers",
            aggregation=Goal.Aggregation.LATEST,
        )
        for day, followers in [(date(2026, 10, 18), 400), (date(2026, 10, 25), 420), (date(2026, 10, 28), 450), (date(2026, 10, 31), 470)]:
            baker.make(Activity, user=user, source=mastodon, type="followers", value=followers, occurred_at=midday(day))
        digest = build_digest(user, date(2026, 11, 2))
        self.assertEqual(digest.range_label, "26 Oct – 1 Nov 2026")
        week = digest.sections[0].goals[0]
        self.assertEqual(week.goal, goal)
        self.assertEqual(week.gained, "+50")
        self.assertEqual(week.previous, "+20")
        self.assertEqual([day.height > 2 for day in week.days], [False, False, True, False, False, True, False])
