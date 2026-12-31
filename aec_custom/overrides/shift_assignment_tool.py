"""Project/WBS bulk assignments without changing upstream HRMS or existing assignments."""
import json

import frappe
from frappe import _
from frappe.utils import cint, getdate, get_link_to_form
from hrms.hr.doctype.shift_assignment_tool.shift_assignment_tool import ShiftAssignmentTool
from hrms.hr.utils import validate_bulk_tool_fields

MAX_BATCH = 100


class LocationShiftAssignmentTool(ShiftAssignmentTool):
    def _check_access(self):
        if self.action != 'Assign Shift':
            frappe.throw(_('Only Assign Shift is available in this location bulk tool.'))
        self.check_permission('read')
        for permission in ('create', 'submit'):
            if not frappe.has_permission('Shift Assignment', permission):
                frappe.throw(_('Shift Assignment create and submit permissions are required.'), frappe.PermissionError)
        if self.company:
            frappe.get_doc('Company', self.company).check_permission('read')

    @frappe.whitelist()
    def get_employees(self, advanced_filters=None):
        self._check_access()
        if advanced_filters is not None and not isinstance(advanced_filters, list):
            frappe.throw(_('Invalid employee filters.'))
        if not self.company or not self.shift_type or not self.start_date:
            return []
        return super().get_employees(advanced_filters=advanced_filters)

    def _validate_project_location(self):
        from aec_custom.project_flow import location_context
        if not self.shift_location:
            frappe.throw(_('Select the Project Shift Location.'))
        context = location_context(self.shift_location)
        if context.company != self.company:
            frappe.throw(_('The Project must belong to the selected Company.'))
        frappe.get_doc('Shift Type', self.shift_type).check_permission('read')

    @frappe.whitelist()
    def bulk_assign(self, employees):
        self._check_access()
        if isinstance(employees, str):
            try:
                employees = json.loads(employees)
            except (ValueError, TypeError):
                frappe.throw(_('Invalid employee selection.'))
        if (not isinstance(employees, list) or not employees
                or len(employees) > MAX_BATCH
                or any(not isinstance(e, str) or not e or len(e) > 140 for e in employees)
                or len(set(employees)) != len(employees)):
            frappe.throw(_('Select 1 to 100 different employees per batch.'))
        validate_bulk_tool_fields(self, ['company', 'shift_type', 'start_date'], employees, 'start_date', 'end_date')
        self._validate_project_location()
        # Serialize competing batches for the same employees before eligibility/overlap checks.
        names = sorted(employees)
        placeholders = ','.join(['%s'] * len(names))
        locked = frappe.db.sql(f'SELECT name FROM `tabEmployee` WHERE name IN ({placeholders}) ORDER BY name FOR UPDATE', names, pluck=True)
        if len(locked) != len(names):
            frappe.throw(_('One or more selected employees no longer exist.'))
        eligible = {e.employee for e in self.get_employees()}
        # Use a current locking read as the request may already have a repeatable-read snapshot.
        ShiftAssignment = frappe.qb.DocType('Shift Assignment')
        overlaps = (self.get_query_for_employees_with_shifts()
                    .where(ShiftAssignment.employee.isin(names)).for_update().run(pluck=True))
        if overlaps:
            frappe.throw(_('Selected employees already have an overlapping shift. Refresh the employee list.'))
        if any(e not in eligible for e in employees):
            frappe.throw(_('Some employees are no longer eligible or already have an overlapping shift. Refresh the employee list.'))
        for employee in employees:
            emp = frappe.get_doc('Employee', employee)
            emp.check_permission('read')
            if emp.company != self.company or emp.status != 'Active':
                frappe.throw(_('Select active employees from the selected Company.'))
        # Run a bounded batch within the current request.
        result = {'success': [], 'failure': []}
        for index, employee in enumerate(employees):
            point = f'wbs_shift_{index}'
            frappe.db.savepoint(point)
            try:
                assignment = frappe.get_doc({
                    'doctype': 'Shift Assignment', 'employee': employee,
                    'company': self.company, 'shift_type': self.shift_type,
                    'start_date': self.start_date, 'end_date': self.end_date,
                    'status': self.status, 'shift_location': self.shift_location,
                })
                assignment.insert()
                assignment.submit()
            except (frappe.ValidationError, frappe.PermissionError):
                frappe.db.rollback(save_point=point)
                result['failure'].append(employee)
            else:
                result['success'].append({'employee': employee, 'doc': get_link_to_form('Shift Assignment', assignment.name)})
        frappe.publish_realtime('completed_bulk_shift_assignment', message=result,
                                doctype='Shift Assignment Tool', after_commit=True)
        return result

