"""Exercise the actual sheet controller with synthetic Frappe services."""
from datetime import datetime, timedelta
from importlib import import_module
from types import ModuleType
from unittest.mock import MagicMock, patch
import sys
import unittest

from aec_custom.flexible_hours import paired_hours


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def check_permission(self, permission):
        pass

    def set(self, key, value):
        self[key] = value

    def get_doc_before_save(self):
        return self.old

    def is_new(self):
        return not self.name

    def append(self, key, values):
        item = Row(values)
        self[key].append(item)
        return item

    def as_dict(self):
        return self

    def save(self):
        self.validate()


def reject(message, kind=ValueError):
    raise kind(message)


class FlexibleTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 4, 2, 9)
        self.day = self.start.date()
        self.pairs = [Row(name=str(i), log_type='IN' if i % 2 == 0 else 'OUT', time=self.start+timedelta(hours=h),
                          device_id='WBS SELF SERVICE', skip_auto_attendance=1,
                          custom_selfie__photo=f'/private/files/{i}.jpg') for i, h in enumerate([0,3,4,9])]
        f = self.f = MagicMock()
        f._, f._dict, f.throw = str, Row, reject
        f.ValidationError, f.PermissionError = ValueError, PermissionError
        f.whitelist.side_effect = lambda *a, **kw: lambda fn: fn
        f.validate_and_sanitize_search_inputs.side_effect = lambda fn: fn
        f.get_roles.return_value = ['HR Manager']
        f.get_installed_apps.return_value = ['aec_custom']
        f.db.sql.return_value = []
        f.db.exists.side_effect = lambda dt, filters: dt == 'File' or filters.get('employee') == 'E' and filters.get('custom_wbs_work_date') == self.day
        f.db.get_values.return_value = self.pairs
        f.get_list.side_effect = lambda dt, **kw: ['E'] if kw.get('pluck') else [Row(name='E', employee_name='Example')]
        f.get_all.return_value = []
        f.get_doc.side_effect = self.document
        f.session = Row(user='HR')
        model = ModuleType('frappe.model.document')
        model.Document = Row
        util = MagicMock()
        util.getdate.side_effect = lambda d=None: d or self.day
        util.get_datetime.side_effect = lambda d: d
        util.cint.side_effect = int
        with patch.dict(sys.modules, {'frappe': f, 'frappe.model.document': model, 'frappe.utils': util}):
            sys.modules.pop('aec_custom.project_flow', None)
            p = self.p = import_module('aec_custom.project_flow')
        self.site = Row(project='P', company='C', location='L', parent_wbs='ROOT')
        p.location_context = MagicMock(return_value=self.site)
        p.descendants = MagicMock(return_value=[Row(name='W', project='P', is_group=0, is_manpower=1)])
        self.sheet = p.ProjectAttendanceSheet(name='S', status='Draft', shift_location='L', sheet_date=self.day,
                                               flags=Row(), employees=[])
        self.created = []

    def document(self, dt, name=None):
        if isinstance(dt, dict):
            item = Row(dt, flags=Row(), name='A', docstatus=0)
            item.insert = lambda: self.p.validate_attendance(item)
            item.submit = lambda: (self.p.validate_attendance(item), self.created.append(item))
            return item
        if dt == 'Project Attendance Sheet':
            return self.sheet
        return Row(status='Active', company='C')

    def select(self):
        self.sheet.load_checkins(selected='["E"]')
        self.assertEqual(len(self.sheet.employees), 1)
        row = self.sheet.employees[0]
        row.wbs = 'W'
        return row

    def test_workday_allocated_once_and_break_excluded(self):
        row = self.select()
        self.assertEqual(row.hours, 8)
        self.assertEqual(self.sheet.post_attendance()['posted'], 1)
        self.assertEqual(self.sheet.post_attendance()['posted'], 0)
        self.assertEqual(len(self.created), 1)
        doc = self.created[0]
        self.assertEqual((doc.working_hours, doc.custom_wbs, doc.custom_project, doc.shift), (8, 'W', 'P', None))
        self.assertEqual(self.f.db.set_value.call_count, 4)

    def test_edited_hours_need_review_before_posting(self):
        row = self.select()
        row.hours = 99
        with self.assertRaises(ValueError):
            self.sheet.post_attendance()
        self.assertFalse(self.created)

    def test_guard_user_and_row_scope(self):
        self.f.get_roles.return_value = ['Employee']
        with self.assertRaises(PermissionError):
            self.sheet.pending_employees()
        self.f.get_roles.return_value = ['HR Manager']
        with self.assertRaises(ValueError):
            self.sheet.load_checkins(selected=['not permitted'])

    def test_ordinary_assignment_still_required(self):
        with self.assertRaises(ValueError):
            self.p._sheet_assignment('other', self.day, 'L')

    def test_overnight(self):
        self.pairs[1].time = self.start + timedelta(hours=16)
        self.assertEqual(paired_hours(self.pairs[:2], self.day),16)

    def test_bad_pairs_and_missing_image(self):
        for key, value in [('log_type','OUT'), ('custom_selfie__photo',None), ('custom_project','foreign'),
                           ('custom_shift_location','other'), ('attendance','exists'), ('device_id','other'),
                           ('skip_auto_attendance',0), ('time',self.start + timedelta(hours=3))]:
            with self.subTest(key=key), patch.dict(self.pairs[0], {key:value}), self.assertRaises(ValueError):
                self.p._flex_logs('E',self.day,self.site,False)
        self.pairs.pop()
        with self.assertRaises(ValueError):
            self.p._flex_logs('E',self.day,self.site,False)

    def test_recheck_after_draft(self):
        self.select()
        self.pairs[-1].custom_selfie__photo = None
        with self.assertRaises(ValueError):
            self.sheet.post_attendance()
        self.assertFalse(self.created)

    def test_missing_or_foreign_wbs(self):
        row = self.select()
        for wbs in (None,'other'):
            row.wbs = wbs
            with self.assertRaises(ValueError):
                self.sheet.post_attendance()
        self.assertFalse(self.created)

    def test_marker_not_accepted_from_client(self):
        with self.assertRaises(ValueError):
            self.p.checkin_context(Row(flags=Row(aec_flexible=True), custom_wbs_work_date=self.day,
                                      device_id='WBS SELF SERVICE'))

    def test_unauthorized_manual_attendance(self):
        with self.assertRaises(ValueError):
            self.p.validate_attendance(Row(employee='E', custom_project='P', attendance_date=self.day,
                                           flags=Row(aec_flexible_allocation=True)))
