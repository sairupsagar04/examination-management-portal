"""Admin analytics + statistical moderation report.

The moderation report is plain statistics, labelled as such: for each
examiner we compare their mean awarded percentage against the whole cohort
using a z-score with the standard error of the mean. A flag means "worth a
human look", never an automatic verdict — small samples and genuinely
different cohorts produce flags too, which the UI text explains.
"""
import math

from ..repositories import analytics as analytics_repo
from ..repositories import bookings as bookings_repo
from ..repositories import catalog as catalog_repo
from ..repositories import slots as slots_repo
from ..repositories import users as users_repo

MIN_SAMPLE_FOR_FLAG = 5
Z_FLAG_THRESHOLD = 2.0


def _stddev_from_moments(mean, mean_sq):
    if mean is None or mean_sq is None:
        return None
    variance = max(mean_sq - mean * mean, 0.0)  # guard tiny negative float error
    return math.sqrt(variance)


class AnalyticsService:
    def __init__(self, db):
        self.db = db

    def admin_dashboard_stats(self):
        with self.db.read() as con:
            return {
                "total_students": users_repo.count_users_by_role(con, "Student"),
                "total_examiners": users_repo.count_users_by_role(con, "Examiner"),
                "pending_approvals": len(users_repo.list_pending_users(con)),
                "total_courses": len(catalog_repo.list_courses(con)),
                "total_examinations": catalog_repo.count_examinations(con),
                "upcoming_slots": slots_repo.count_upcoming_slots(con),
                "total_bookings": bookings_repo.count_bookings(con),
                "waitlisted": bookings_repo.count_bookings(con, status="Waitlisted"),
            }

    def analytics_page(self):
        with self.db.read() as con:
            return {
                "utilisation": analytics_repo.slot_utilisation_by_exam(con),
                "examiner_load": analytics_repo.examiner_load(con),
                "result_distribution": analytics_repo.result_distribution_by_course(con),
                "approval_turnaround_hours": analytics_repo.approval_turnaround_hours(con),
                "totals": analytics_repo.portal_totals(con),
            }

    def moderation_report(self):
        with self.db.read() as con:
            cohort_raw = analytics_repo.cohort_marks_stats(con)
            examiner_rows = analytics_repo.examiner_marks_stats(con)

        cohort = {
            "n": cohort_raw["n"] or 0,
            "mean": round(cohort_raw["mean"], 2) if cohort_raw["mean"] is not None else None,
            "stddev": None,
        }
        cohort_std = _stddev_from_moments(cohort_raw["mean"], cohort_raw["mean_sq"])
        cohort["stddev"] = round(cohort_std, 2) if cohort_std is not None else None

        examiners = []
        for row in examiner_rows:
            n = row["n"] or 0
            mean = row["mean"]
            std = _stddev_from_moments(mean, row["mean_sq"])
            z_score = None
            flagged = False
            if n == 0:
                note = "No evaluations yet."
            elif cohort_std in (None, 0) or cohort["mean"] is None:
                note = "Not enough cohort data to compare."
            else:
                # z of the examiner's mean against the cohort mean, using the
                # standard error (cohort_std / sqrt(n)) so larger samples are
                # held to a tighter band.
                z_score = (mean - cohort["mean"]) / (cohort_std / math.sqrt(n))
                if n < MIN_SAMPLE_FOR_FLAG:
                    note = f"Only {n} evaluation(s); too few to flag reliably."
                elif abs(z_score) > Z_FLAG_THRESHOLD:
                    flagged = True
                    direction = "above" if z_score > 0 else "below"
                    note = (f"Mean is {abs(z_score):.1f} standard errors {direction} "
                            f"the cohort mean. Worth a human review of marking "
                            f"consistency — not proof of bias.")
                else:
                    note = "Within the expected band."
            examiners.append({
                "examiner_name": row["examiner_name"],
                "department": row["department"],
                "n": n,
                "mean": round(mean, 2) if mean is not None else None,
                "stddev": round(std, 2) if std is not None else None,
                "z_score": round(z_score, 2) if z_score is not None else None,
                "flagged": flagged,
                "note": note,
            })
        return {"cohort": cohort, "examiners": examiners}
