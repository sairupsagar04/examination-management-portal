"""Admin catalog management: courses, examinations, rubrics, assignments."""
import sqlite3

from ..errors import ConflictError, DomainError, NotFoundError
from ..repositories import catalog as catalog_repo
from ..repositories import users as users_repo
from . import audit_service, validation

EXAM_TYPES = ("Theory", "Practical", "Viva", "Project")


class CatalogService:
    def __init__(self, db):
        self.db = db

    # ------------------------------------------------------------- courses --
    def create_course(self, actor, course_code, course_name, department, description):
        course_code = validation.require_text(course_code, "Course code", 20).upper()
        course_name = validation.require_text(course_name, "Course name", 120)
        department = validation.require_text(department, "Department", 80)
        description = validation.optional_text(description, 500)
        try:
            with self.db.write() as con:
                course_id = catalog_repo.create_course(
                    con, course_code, course_name, department, description)
                audit_service.record(con, actor, "course.created", "course", course_id,
                                     f"Course {course_code} ({course_name}) created.")
        except sqlite3.IntegrityError:
            raise ConflictError(f"Course code {course_code} already exists.")
        return course_id

    def delete_course(self, actor, course_id):
        with self.db.write() as con:
            course = catalog_repo.get_course(con, course_id)
            if course is None:
                raise NotFoundError("Course not found.")
            try:
                catalog_repo.delete_course(con, course_id)
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "This course has examinations and cannot be deleted. "
                    "Delete or archive its examinations first.")
            audit_service.record(con, actor, "course.deleted", "course", course_id,
                                 f"Course {course['course_code']} deleted.")

    # --------------------------------------------------------- examinations --
    def create_examination(self, actor, course_id, exam_name, exam_type, description):
        exam_name = validation.require_text(exam_name, "Examination name", 150)
        exam_type = validation.validate_choice(exam_type, EXAM_TYPES, "Examination type")
        description = validation.optional_text(description, 500)
        with self.db.write() as con:
            course = catalog_repo.get_course(con, course_id)
            if course is None:
                raise DomainError("Please choose a valid course.")
            exam_id = catalog_repo.create_examination(
                con, course_id, exam_name, exam_type, description)
            audit_service.record(
                con, actor, "examination.created", "examination", exam_id,
                f"Examination '{exam_name}' ({exam_type}) created for {course['course_code']}.")
        return exam_id

    def delete_examination(self, actor, exam_id):
        with self.db.write() as con:
            exam = catalog_repo.get_examination(con, exam_id)
            if exam is None:
                raise NotFoundError("Examination not found.")
            try:
                catalog_repo.delete_examination(con, exam_id)
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "This examination has slots/bookings and cannot be deleted.")
            audit_service.record(con, actor, "examination.deleted", "examination", exam_id,
                                 f"Examination '{exam['exam_name']}' deleted.")

    # -------------------------------------------------------------- rubrics --
    def create_rubric(self, actor, exam_id, criterion_name, maximum_marks, weightage, description):
        criterion_name = validation.require_text(criterion_name, "Criterion name", 120)
        maximum_marks = validation.validate_non_negative_number(maximum_marks, "Maximum marks")
        if maximum_marks <= 0:
            raise DomainError("Maximum marks must be greater than zero.")
        weightage = validation.validate_non_negative_number(weightage, "Weightage")
        description = validation.optional_text(description, 500)
        with self.db.write() as con:
            exam = catalog_repo.get_examination(con, exam_id)
            if exam is None:
                raise NotFoundError("Examination not found.")
            rubric_id = catalog_repo.create_rubric(
                con, exam_id, criterion_name, maximum_marks, weightage, description)
            audit_service.record(
                con, actor, "rubric.created", "rubric", rubric_id,
                f"Rubric criterion '{criterion_name}' (max {maximum_marks:g}, "
                f"weight {weightage:g}) added to '{exam['exam_name']}'.")
        return rubric_id

    def delete_rubric(self, actor, rubric_id):
        with self.db.write() as con:
            rubric = catalog_repo.get_rubric(con, rubric_id)
            if rubric is None:
                raise NotFoundError("Rubric criterion not found.")
            try:
                catalog_repo.delete_rubric(con, rubric_id)
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "This criterion already has evaluation scores and cannot be deleted.")
            audit_service.record(con, actor, "rubric.deleted", "rubric", rubric_id,
                                 f"Rubric criterion '{rubric['criterion_name']}' deleted.")

    # ---------------------------------------------------------- assignments --
    def create_assignment(self, actor, examiner_id, exam_id):
        with self.db.write() as con:
            examiner = users_repo.get_examiner(con, examiner_id)
            exam = catalog_repo.get_examination(con, exam_id)
            if examiner is None or exam is None:
                raise DomainError("Please choose a valid examiner and examination.")
            if examiner["status"] != "Active":
                raise DomainError("That examiner's account is not active yet.")
            try:
                assignment_id = catalog_repo.create_assignment(con, examiner_id, exam_id)
            except sqlite3.IntegrityError:
                raise ConflictError("That examiner is already assigned to this examination.")
            audit_service.record(
                con, actor, "assignment.created", "assignment", assignment_id,
                f"{examiner['name']} assigned to conduct '{exam['exam_name']}' "
                f"({exam['course_code']}).")
        return assignment_id

    def delete_assignment(self, actor, assignment_id):
        with self.db.write() as con:
            assignment = catalog_repo.get_assignment(con, assignment_id)
            if assignment is None:
                raise NotFoundError("Assignment not found.")
            catalog_repo.delete_assignment(con, assignment_id)
            audit_service.record(con, actor, "assignment.deleted", "assignment",
                                 assignment_id, "Examiner assignment removed.")

    # -------------------------------------------------------------- settings --
    def update_settings(self, actor, department_rule, booking_open):
        department_rule = validation.validate_choice(
            department_rule, ("any", "same", "different"), "Department rule")
        with self.db.write() as con:
            catalog_repo.set_setting(con, "department_rule", department_rule)
            catalog_repo.set_setting(con, "booking_open", "1" if booking_open else "0")
            audit_service.record(
                con, actor, "settings.updated", "settings", None,
                f"Settings updated: department_rule={department_rule}, "
                f"booking_open={'yes' if booking_open else 'no'}.")
