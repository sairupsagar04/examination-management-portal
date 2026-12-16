"""Analytics + statistical-moderation aggregate queries.

These are read-only reporting queries. They deliberately use CTEs and
aggregate expressions so the numbers are computed in SQL, not by loading
tables into Python.
"""
from . import row_to_dict, rows_to_dicts


def slot_utilisation_by_exam(con):
    """Booked seats vs capacity per examination (non-closed slots)."""
    return rows_to_dicts(
        con.execute(
            """WITH slot_totals AS (
                   SELECT exam_id,
                          SUM(max_capacity) AS capacity,
                          SUM(max_capacity - available_seats) AS booked
                   FROM examination_slots
                   WHERE status != 'Closed'
                   GROUP BY exam_id
               )
               SELECT e.exam_name, c.course_code,
                      COALESCE(t.capacity, 0) AS capacity,
                      COALESCE(t.booked, 0)   AS booked,
                      CASE WHEN COALESCE(t.capacity, 0) = 0 THEN 0
                           ELSE ROUND(100.0 * t.booked / t.capacity, 1)
                      END AS utilisation_pct
               FROM examinations e
               JOIN courses c ON c.course_id = e.course_id
               LEFT JOIN slot_totals t ON t.exam_id = e.exam_id
               ORDER BY utilisation_pct DESC, c.course_code"""
        ).fetchall()
    )


def examiner_load(con):
    """Slots run, students booked, evaluations completed per examiner.

    RANK() window function shows relative load at a glance.
    """
    return rows_to_dicts(
        con.execute(
            """WITH load AS (
                   SELECT ex.examiner_id, ex.name AS examiner_name, ex.department,
                          COUNT(DISTINCT s.slot_id) AS slot_count,
                          COUNT(DISTINCT CASE WHEN b.status IN ('Booked', 'Evaluated')
                                              THEN b.booking_id END) AS booking_count,
                          COUNT(DISTINCT ev.evaluation_id) AS evaluated_count
                   FROM examiners ex
                   LEFT JOIN examination_slots s ON s.examiner_id = ex.examiner_id
                   LEFT JOIN bookings b ON b.slot_id = s.slot_id
                   LEFT JOIN evaluations ev ON ev.examiner_id = ex.examiner_id
                   GROUP BY ex.examiner_id
               )
               SELECT *, RANK() OVER (ORDER BY booking_count DESC) AS load_rank
               FROM load
               ORDER BY booking_count DESC, examiner_name"""
        ).fetchall()
    )


def result_distribution_by_course(con):
    """Grade-band counts and average percentage per course."""
    return rows_to_dicts(
        con.execute(
            """SELECT c.course_code, c.course_name,
                      COUNT(ev.evaluation_id) AS evaluated,
                      ROUND(AVG(ev.percentage), 1) AS avg_percentage,
                      SUM(CASE WHEN ev.percentage >= 90 THEN 1 ELSE 0 END) AS band_a,
                      SUM(CASE WHEN ev.percentage >= 75 AND ev.percentage < 90 THEN 1 ELSE 0 END) AS band_b,
                      SUM(CASE WHEN ev.percentage >= 60 AND ev.percentage < 75 THEN 1 ELSE 0 END) AS band_c,
                      SUM(CASE WHEN ev.percentage >= 40 AND ev.percentage < 60 THEN 1 ELSE 0 END) AS band_d,
                      SUM(CASE WHEN ev.percentage < 40 THEN 1 ELSE 0 END) AS band_f
               FROM courses c
               LEFT JOIN examinations e ON e.course_id = c.course_id
               LEFT JOIN bookings b ON b.exam_id = e.exam_id
               LEFT JOIN evaluations ev ON ev.booking_id = b.booking_id
               GROUP BY c.course_id
               ORDER BY c.course_code"""
        ).fetchall()
    )


def approval_turnaround_hours(con):
    """Average hours from registration to admin approval (None if no data)."""
    row = con.execute(
        """SELECT AVG((julianday(approved_at) - julianday(created_at)) * 24.0) AS hours
           FROM users WHERE approved_at IS NOT NULL"""
    ).fetchone()
    return round(row["hours"], 1) if row and row["hours"] is not None else None


def portal_totals(con):
    return row_to_dict(
        con.execute(
            """SELECT
                   (SELECT COUNT(*) FROM bookings) AS bookings,
                   (SELECT COUNT(*) FROM bookings WHERE status = 'Waitlisted') AS waitlisted,
                   (SELECT COUNT(*) FROM evaluations) AS evaluations,
                   (SELECT ROUND(AVG(percentage), 1) FROM evaluations) AS avg_percentage"""
        ).fetchone()
    )


# ------------------------------------------------- statistical moderation --
def cohort_marks_stats(con):
    """Count / mean / mean-of-squares of all evaluation percentages.

    SQLite has no STDDEV aggregate; variance is recovered in Python from
    E[x^2] - E[x]^2, which is exact enough for percentages in [0, 100].
    """
    return row_to_dict(
        con.execute(
            """SELECT COUNT(*) AS n,
                      AVG(percentage) AS mean,
                      AVG(percentage * percentage) AS mean_sq
               FROM evaluations"""
        ).fetchone()
    )


def examiner_marks_stats(con):
    return rows_to_dicts(
        con.execute(
            """SELECT ex.examiner_id, ex.name AS examiner_name, ex.department,
                      COUNT(ev.evaluation_id) AS n,
                      AVG(ev.percentage) AS mean,
                      AVG(ev.percentage * ev.percentage) AS mean_sq
               FROM examiners ex
               LEFT JOIN evaluations ev ON ev.examiner_id = ex.examiner_id
               GROUP BY ex.examiner_id
               ORDER BY ex.name"""
        ).fetchall()
    )
