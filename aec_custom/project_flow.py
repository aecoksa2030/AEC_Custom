"""Project -> location -> daily Manpower WBS attendance workflow."""
import json
from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate, get_datetime, now_datetime, get_link_to_form
from .flexible_hours import paired_hours

MAX_ROWS = 100
_FLEX = object()
_WORKDAY = 'custom_wbs_work_date'


def require_installed():
    if 'aec_custom' not in frappe.get_installed_apps():
        frappe.throw(_('This site does not have the WBS app installed.'))


def fail(message):
    frappe.throw(_(message))


def parent_wbs(project):
    groups = frappe.get_all('WBS', filters={'project': project, 'is_group': 1, 'disabled': 0},
                            fields=['name', 'parent_wbs'])
    roots = [r.name for r in groups if not r.parent_wbs]
    if len(roots) != 1:
        fail('The Project must have exactly one enabled parent group WBS without a parent. Configure the WBS tree first.')
    return roots[0]


def project_context(project, permissions=True):
    require_installed()
    p = frappe.get_doc('Project', project)
    if permissions:
        p.check_permission('read')
    root = parent_wbs(project)
    if permissions:
        frappe.get_doc('WBS', root).check_permission('read')
    return frappe._dict(project=p.name, project_title=p.project_name, parent_wbs=root, company=p.company)


@frappe.whitelist()
def get_project_context(project):
    if not frappe.has_permission('Shift Location', 'read'):
        frappe.throw(_('Not permitted'), frappe.PermissionError)
    return project_context(project)


def location_context(name, permissions=True):
    location = frappe.get_doc('Shift Location', name)
    if permissions:
        location.check_permission('read')
    if not location.get('custom_project'):
        fail('Configure a Project on the Shift Location before using the new attendance flow.')
    context = project_context(location.custom_project, permissions)
    if location.custom_parent_wbs != context.parent_wbs:
        fail('The Shift Location parent WBS is out of date. Save the location after correcting the Project WBS tree.')
    context.location = location.name
    return context


def validate_location(doc, method=None):
    require_installed()
    if not doc.custom_project:
        fail('Select a Project for this Shift Location.')
    # Serialize the one-location and one-parent invariants per Project.
    frappe.db.get_value('Project', doc.custom_project, 'name', for_update=True)
    old = doc.get_doc_before_save()
    if old and old.custom_project and old.custom_project != doc.custom_project:
        fail('A configured location cannot be moved to another Project. Review existing assignments with HR.')
    context = project_context(doc.custom_project)
    other = frappe.db.sql('SELECT name FROM `tabShift Location` WHERE custom_project=%s AND name!=%s FOR UPDATE',
                          (doc.custom_project, doc.name or ''))
    if other:
        fail('This Project already has a Shift Location. One Project can have only one location.')
    doc.custom_parent_wbs = context.parent_wbs
    doc.custom_project_title = context.project_title
    doc.location_name = context.project


def rename_location(doc, method=None):
    if doc.custom_project and doc.name != doc.custom_project:
        new = frappe.rename_doc('Shift Location', doc.name, doc.custom_project, force=True)
        doc.name = new


def before_rename_location(doc, method, old, new, merge=False):
    if doc.custom_project and (new != doc.custom_project or merge):
        fail('Project locations must keep their Project identifier as their name and cannot be merged.')


def validate_wbs(doc, method=None):
    require_installed()
    if not doc.project:
        return  # The existing WBS controller supplies the normal required-Project validation.
    frappe.db.get_value('Project', doc.project, 'name', for_update=True)
    if cint(doc.is_group) and not doc.parent_wbs and not cint(doc.disabled):
        others = frappe.db.sql('''SELECT name FROM `tabWBS` WHERE project=%s AND is_group=1
            AND disabled=0 AND COALESCE(parent_wbs,'')='' AND name!=%s FOR UPDATE''', (doc.project, doc.name or ''))
        if others:
            fail('This Project already has a parent WBS. Add this WBS beneath the existing parent.')
    if not doc.is_new():
        used = frappe.db.exists('Shift Location', {'custom_parent_wbs': doc.name})
        old = doc.get_doc_before_save()
        if used and old and (old.project != doc.project or doc.parent_wbs or not cint(doc.is_group) or cint(doc.disabled)):
            fail('This parent WBS is used by a Shift Location and cannot be moved, disabled or converted.')


def descendants(root):
    rows = frappe.get_all('WBS', fields=['name', 'parent_wbs', 'project', 'is_manpower', 'is_group', 'disabled'])
    children = {}
    for row in rows:
        children.setdefault(row.parent_wbs, []).append(row)
    result, seen, queue = [], {root}, [root]
    while queue:
        current = queue.pop()
        for row in children.get(current, []):
            if row.name in seen:
                fail('The WBS tree contains a cycle. Correct it before allocating attendance.')
            seen.add(row.name)
            # Disabled branches are not available for work allocation.
            if not cint(row.disabled):
                result.append(row)
                queue.append(row.name)
    return result


def validate_child(name, context):
    allowed = {w.name for w in descendants(context.parent_wbs)
               if w.project == context.project and cint(w.is_manpower) and not cint(w.is_group)}
    if name not in allowed:
        fail('Choose an enabled child Manpower WBS beneath the location parent WBS, in the same Project.')
    frappe.get_doc('WBS', name).check_permission('read')


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def child_wbs_query(doctype, txt, searchfield, start, page_len, filters):
    require_installed()
    filters = frappe.parse_json(filters) if isinstance(filters, str) else filters or {}
    context = location_context(filters.get('location'))
    names = [w.name for w in descendants(context.parent_wbs)
             if w.project == context.project and cint(w.is_manpower) and not cint(w.is_group)]
    if not names:
        return []
    rows = frappe.get_list('WBS', filters={'name': ['in', names]},
                           or_filters={'name': ['like', '%' + txt + '%'], 'wbs_name': ['like', '%' + txt + '%']},
                           fields=['name', 'wbs_name'], start=start, page_length=min(cint(page_len), 50), order_by='name')
    return [[r.name, r.wbs_name] for r in rows]


def validate_assignment(doc, method=None):
    require_installed()
    if doc.docstatus == 2:
        return
    # Preserve historical submitted records; only new/draft assignments adopt the new model.
    if not doc.is_new() and doc.get_doc_before_save() and doc.get_doc_before_save().docstatus == 1:
        return
    if not doc.shift_location:
        fail('Select the Project Shift Location before assigning a shift.')
    context = location_context(doc.shift_location)
    if doc.company != context.company:
        fail('The Shift Location Project must belong to the employee Company.')
    doc.custom_project = None
    doc.custom_wbs = None


def assignment_for(employee, day, location=None):
    day = getdate(day)
    rows = frappe.get_all('Shift Assignment', filters={'employee': employee, 'docstatus': 1,
        'status': 'Active', 'start_date': ['<=', day]},
        or_filters=[['end_date', '>=', day], ['end_date', 'is', 'not set']],
        fields=['name', 'shift_type', 'shift_location'])
    if len(rows) != 1:
        fail('Exactly one active Shift Assignment must cover the employee and day; a day cannot be split.')
    row = rows[0]
    if not row.shift_location or (location and row.shift_location != location):
        fail('The employee is not assigned to this Project Shift Location on that day.')
    return row


def uses_project_location(employee, day):
    """Enforce WBS allocation whenever an applicable assignment is mapped."""
    return bool(frappe.db.sql("""SELECT 1 FROM `tabShift Assignment` a
        JOIN `tabShift Location` l ON a.shift_location=l.name
        WHERE a.employee=%s AND a.docstatus=1 AND a.status='Active'
        AND a.start_date<=%s AND (a.end_date IS NULL OR a.end_date>=%s)
        AND COALESCE(l.custom_project,'')<>'' LIMIT 1""", (employee, day, day)))


def enable_flexible_punch(doc, state):
    """Called only by the self-service handler after its ticket and selfie checks."""
    doc.flags.aec_flexible = _FLEX
    doc.custom_wbs_work_date = getdate(state['work_date'])
    doc.skip_auto_attendance = 1
    doc.custom_project = state['project'] or None
    doc.custom_shift_location = state['location'] or None


def checkin_context(doc, method=None):
    """Stamp Project/location at capture; WBS is intentionally selected later by HR."""
    require_installed()
    old = doc.get_doc_before_save()
    if doc.get(_WORKDAY) or (old and old.get(_WORKDAY)):
        if doc.is_new():
            if doc.flags.get('aec_flexible') is not _FLEX or doc.device_id != 'WBS SELF SERVICE':
                fail('Flexible punches must come from the attendance camera.')
            doc.skip_auto_attendance = 1
            doc.custom_attendance_wbs = ''
        elif not old or any(str(old.get(k) or '') != str(doc.get(k) or '') for k in
                (_WORKDAY, 'employee', 'time', 'log_type', 'device_id', 'custom_project', 'custom_shift_location',
                 'skip_auto_attendance', 'custom_selfie__photo', 'attendance')):
            fail('This verified punch cannot be changed manually. Review it on the Project Attendance Sheet.')
        return
    if not doc.is_new():
        return
    frappe.db.get_value('Employee', doc.employee, 'name', for_update=True)
    if not doc.shift_start or not doc.shift:
        return  # Ordinary off-shift logs remain available; not eligible for daily posting.
    if not uses_project_location(doc.employee, getdate(doc.shift_start)):
        if doc.get('custom_project') or doc.get('custom_shift_location'):
            fail('Configure the assigned Project Shift Location first.')
        return
    assignment = assignment_for(doc.employee, getdate(doc.shift_start))
    context = location_context(assignment.shift_location, permissions=False)
    doc.custom_project = context.project
    doc.custom_shift_location = context.location
    doc.custom_attendance_wbs = ''


def _can_allocate():
    if frappe.session.user != 'Administrator' and not set(frappe.get_roles()).intersection(
            {'HR Manager', 'HR User', 'System Manager', 'Project Attendance Poster'}):
        frappe.throw(_('HR attendance allocation permission required.'), frappe.PermissionError)


def _flex_day(employee, day):
    return frappe.db.exists('Employee Checkin', {'employee': employee, _WORKDAY: getdate(day)})


def _sheet_assignment(employee, day, location):
    if _flex_day(employee, day):
        _can_allocate()
        return frappe._dict(shift_type=None, shift_location=location, flexible=True)
    return assignment_for(employee, day, location)


def _flex_logs(employee, day, context, lock):
    _can_allocate()
    day = getdate(day)
    rows = frappe.db.get_values('Employee Checkin', {'employee': employee, _WORKDAY: day},
        ['name', 'time', 'log_type', 'attendance', 'device_id', 'custom_project', 'custom_shift_location',
         'skip_auto_attendance', 'custom_selfie__photo'], as_dict=True, order_by='time asc, creation asc',
        for_update=lock)
    for row in rows:
        frappe.get_doc('Employee Checkin', row.name).check_permission('read')
        if (row.attendance or not row.skip_auto_attendance or row.device_id != 'WBS SELF SERVICE'
                or not row.custom_selfie__photo
                or (row.custom_project and row.custom_project != context.project)
                or (row.custom_shift_location and row.custom_shift_location != context.location)):
            fail('Review the employee, project, private selfies and existing attendance before allocating.')
        if not frappe.db.exists('File', {'attached_to_doctype': 'Employee Checkin', 'attached_to_name': row.name,
                'attached_to_field': 'custom_selfie__photo', 'file_url': row.custom_selfie__photo, 'is_private': 1}):
            fail('A verified private selfie is missing.')
    start = datetime.combine(day, datetime.min.time())
    if frappe.db.exists('Employee Checkin', {'employee': employee, _WORKDAY: ['is', 'not set'],
            'shift_start': ['between', [start, start + timedelta(days=1) - timedelta(microseconds=1)]]}):
        fail('Scheduled and flexible punches overlap. Ask HR to reconcile this workday.')
    try:
        hours = paired_hours(rows, day)
    except ValueError as error:
        fail(str(error))
    return rows, ('Present', hours, 0, 0, rows[0].time, rows[-1].time)


def day_logs(employee, day, assignment, context, lock=False):
    if assignment.get('flexible'):
        return _flex_logs(employee, day, context, lock)
    # Native shift_start groups early and overnight punches into their correct workday.
    start = datetime.combine(getdate(day), datetime.min.time())
    logs = frappe.get_all('Employee Checkin', filters={'employee': employee, 'shift': assignment.shift_type, _WORKDAY: ['is', 'not set'],
        'shift_start': ['between', [start, start + timedelta(days=1) - timedelta(microseconds=1)]]},
        fields=['name', 'employee', 'log_type', 'time', 'shift', 'shift_start', 'shift_end',
                'attendance', 'offshift', 'custom_project', 'custom_shift_location'], order_by='time,creation')
    if lock and logs:
        names = [r.name for r in logs]
        logs = frappe.db.sql('''SELECT name,employee,log_type,time,shift,shift_start,shift_end,
             attendance,offshift,custom_project,custom_shift_location FROM `tabEmployee Checkin`
             WHERE employee=%s AND shift=%s AND shift_start>=%s AND shift_start<%s AND custom_wbs_work_date IS NULL
             ORDER BY time,creation FOR UPDATE''',
             (employee, assignment.shift_type, start, start+timedelta(days=1)), as_dict=True)
    for row in logs:
        frappe.get_doc('Employee Checkin', row.name).check_permission('read')
        if row.attendance:
            fail('A check-in is already linked to Attendance. Review the existing attendance before posting.')
        if row.offshift or (row.custom_project and row.custom_project != context.project) or (
                row.custom_shift_location and row.custom_shift_location != context.location):
            fail('The check-ins do not belong to the selected Project Shift Location.')
    if not logs:
        fail('No shift check-ins were found for this employee and day.')
    expected = 'IN'
    for row in logs:
        if row.log_type != expected:
            fail('Check-ins must form complete IN/OUT pairs. Ask HR to review missing or duplicate punches.')
        expected = 'OUT' if expected == 'IN' else 'IN'
    if expected != 'IN':
        fail('Check-out is missing. Complete the IN/OUT pair before posting attendance.')
    shift = frappe.get_doc('Shift Type', assignment.shift_type)
    result = shift.get_attendance(logs, shift.working_hours_threshold_for_absent, shift.working_hours_threshold_for_half_day)
    if not result[4] or not result[5] or result[5] <= result[4]:
        fail('Check-out must be after check-in.')
    return logs, result


def _same_sheet(before, after):
    fields = ['shift_location', 'project', 'parent_wbs', 'sheet_date', 'status']
    row_fields = ['employee', 'wbs', 'shift', 'check_in', 'check_out', 'hours', 'attendance']
    return ([str(before.get(f) or '') for f in fields] == [str(after.get(f) or '') for f in fields]
            and [[str(r.get(f) or '') for f in row_fields] for r in before.employees]
            == [[str(r.get(f) or '') for f in row_fields] for r in after.employees])


class ProjectAttendanceSheet(Document):
    def validate(self):
        require_installed()
        old = self.get_doc_before_save()
        if old and old.status == 'Posted':
            if not _same_sheet(old, self):
                fail('Posted Project Attendance cannot be edited. Review corrections with HR.')
            return
        if self.status == 'Posted' and not self.flags.get('posting_project_attendance'):
            fail('Use Post Attendance to post this sheet.')
        context = location_context(self.shift_location)
        self.project, self.parent_wbs = context.project, context.parent_wbs
        if not self.sheet_date or getdate(self.sheet_date) > getdate():
            fail('Choose today or an earlier attendance date.')
        names = [r.employee for r in self.employees]
        if len(names) > MAX_ROWS or any(not n for n in names) or len(set(names)) != len(names):
            fail('Use at most 100 different employees on a sheet. Each employee can have only one WBS for the day.')
        for row in self.employees:
            emp = frappe.get_doc('Employee', row.employee)
            emp.check_permission('read')
            if emp.status != 'Active' or emp.company != context.company:
                fail('Select active employees from the Project Company.')
            assignment = _sheet_assignment(row.employee, self.sheet_date, self.shift_location)
            if assignment.get('flexible') and not self.flags.get('posting_project_attendance'):
                if row.shift:
                    fail('Reload this employee to review flexible check-ins before allocating.')
                try:
                    _, result = day_logs(row.employee, self.sheet_date, assignment, context)
                    row.check_in, row.check_out, row.hours, row.attendance_status = result[4], result[5], result[1], result[0]
                    row.message = 'Review paired hours and the selected project before posting as Present.'
                except frappe.ValidationError:
                    row.check_in = row.check_out = row.attendance_status = None
                    row.hours = 0
                    row.message = 'Check the pair, project, selfie and existing attendance before posting.'
            if row.wbs:
                validate_child(row.wbs, context)
            if row.attendance and not self.flags.get('posting_project_attendance'):
                fail('Attendance references are set only by Post Attendance.')

    def on_trash(self):
        if self.status == 'Posted' or any(r.attendance for r in self.employees):
            fail('Posted Project Attendance cannot be deleted.')

    @frappe.whitelist()
    def pending_employees(self):
        """List only permitted, unposted workdays. HR explicitly selects rows for this project."""
        self.check_permission('write' if not self.is_new() else 'create')
        _can_allocate()
        if self.status == 'Posted' or not self.sheet_date or getdate(self.sheet_date) > getdate():
            fail('Choose a draft sheet and a valid workday.')
        context = location_context(self.shift_location)
        candidates = set(frappe.get_list('Employee Checkin', filters={_WORKDAY: getdate(self.sheet_date),
            'device_id': 'WBS SELF SERVICE', 'attendance': ['is', 'not set']},
            or_filters=[['custom_shift_location', 'is', 'not set'], ['custom_shift_location', '=', context.location]],
            pluck='employee', limit_page_length=0))
        if not candidates:
            return []
        return frappe.get_list('Employee', filters={'status': 'Active', 'company': context.company,
            'name': ['in', sorted(candidates)]}, fields=['name', 'employee_name'], order_by='employee_name',
            limit_page_length=0)

    @frappe.whitelist()
    def load_checkins(self, selected=None):
        self.check_permission('write' if not self.is_new() else 'create')
        if self.status == 'Posted':
            fail('Posted sheets cannot reload check-ins.')
        self.validate()
        context = location_context(self.shift_location)
        # Employee get_list preserves User Permissions; no blanket ignore_permissions.
        permitted = set(frappe.get_list('Employee', filters={'status': 'Active', 'company': context.company},
                                       pluck='name', limit_page_length=0))
        assignments = frappe.get_all('Shift Assignment', filters={'shift_location': self.shift_location,
            'docstatus': 1, 'status': 'Active', 'start_date': ['<=', self.sheet_date]},
            or_filters=[['end_date', '>=', self.sheet_date], ['end_date', 'is', 'not set']], pluck='employee')
        previous = {r.employee: r.wbs for r in self.employees}
        if isinstance(selected, str):
            selected = json.loads(selected)
        if selected is not None:
            if (not isinstance(selected, list) or not selected or len(selected) > MAX_ROWS
                    or not all(isinstance(name, str) for name in selected)
                    or not set(selected).issubset(
                        {r.name for r in self.pending_employees()})):
                fail('Choose available employees for this project and workday.')
            employees = sorted((set(selected) | set(previous)) & permitted)
        else:
            employees = sorted((set(assignments) | set(previous)) & permitted)
        if len(employees) > MAX_ROWS:
            fail('More than 100 employees are assigned. Create separate sheets with selected employees.')
        self.set('employees', [])
        for employee in employees:
            row = self.append('employees', {'employee': employee, 'wbs': previous.get(employee), 'message': ''})
            try:
                assignment = _sheet_assignment(employee, self.sheet_date, self.shift_location)
                logs, result = day_logs(employee, self.sheet_date, assignment, context)
                row.shift, row.check_in, row.check_out, row.hours = assignment.shift_type, result[4], result[5], result[1]
                row.attendance_status = result[0]
                if assignment.get('flexible'):
                    row.message = 'Review paired hours and the selected project before posting as Present.'
            except frappe.ValidationError:
                # Do not turn a rejected/missing day into silently generated attendance.
                row.message = 'Review missing or invalid punches, project conflicts or existing attendance in Employee Checkin.'
        return self.as_dict()

    @frappe.whitelist()
    def post_attendance(self):
        require_installed()
        if self.is_new():
            fail('Save the sheet before posting.')
        # Ignore browser-supplied row values: reload the saved sheet after acquiring its lock.
        frappe.db.sql('SELECT name FROM `tabProject Attendance Sheet` WHERE name=%s FOR UPDATE', self.name)
        sheet = frappe.get_doc('Project Attendance Sheet', self.name)
        sheet.check_permission('write')
        if sheet.status == 'Posted':
            return {'posted': 0, 'already_posted': True}
        for permission in ['create', 'submit']:
            if not frappe.has_permission('Attendance', permission):
                frappe.throw(_('Attendance create and submit permissions are required.'), frappe.PermissionError)
        if not frappe.has_permission('Employee Checkin', 'write'):
            frappe.throw(_('Employee Checkin write permission is required to link attendance.'), frappe.PermissionError)
        reviewed = {r.employee: (r.check_in, r.check_out, r.hours) for r in sheet.employees}
        sheet.validate()
        if not sheet.employees:
            fail('Load or select employees before posting.')
        context = location_context(sheet.shift_location)
        names = sorted(r.employee for r in sheet.employees)
        frappe.db.sql('SELECT name FROM `tabEmployee` WHERE name IN %(names)s ORDER BY name FOR UPDATE', {'names': tuple(names)})
        plan = []
        for row in sheet.employees:
            if not row.wbs:
                fail('Select a child Manpower WBS for every employee before posting.')
            validate_child(row.wbs, context)
            existing = frappe.db.sql('SELECT name FROM `tabAttendance` WHERE employee=%s AND attendance_date=%s AND docstatus<2 FOR UPDATE',
                                     (row.employee, sheet.sheet_date))
            if existing:
                fail('Attendance already exists for this employee and day. A day cannot be split.')
            assignment = _sheet_assignment(row.employee, sheet.sheet_date, sheet.shift_location)
            logs, result = day_logs(row.employee, sheet.sheet_date, assignment, context, lock=True)
            if assignment.get('flexible'):
                start, end, hours = reviewed[row.employee]
                if (not start or not end or get_datetime(start) != result[4] or get_datetime(end) != result[5]
                        or abs(float(hours or 0) - result[1]) > 0.00001):
                    fail('The flexible punches changed. Reload the hours, review and save before posting.')
            for log in logs:
                frappe.get_doc('Employee Checkin', log.name).check_permission('write')
            plan.append((row, assignment, logs, result))
        # All rows checked first; any failure below rolls back the whole request.
        for row, assignment, logs, result in plan:
            status, hours, late, early, in_time, out_time = result
            attendance = frappe.get_doc({'doctype': 'Attendance', 'employee': row.employee,
                'attendance_date': sheet.sheet_date, 'company': context.company, 'status': status,
                'shift': assignment.shift_type, 'working_hours': hours, 'late_entry': late, 'early_exit': early,
                'in_time': in_time, 'out_time': out_time, 'custom_project': context.project,
                'custom_shift_location': context.location, 'custom_parent_wbs': context.parent_wbs,
                'custom_wbs': row.wbs, 'custom_project_attendance_sheet': sheet.name})
            if assignment.get('flexible'):
                attendance.flags.aec_flexible_allocation = _FLEX
            attendance.insert()
            attendance.submit()
            for log in logs:
                frappe.db.set_value('Employee Checkin', log.name, 'attendance', attendance.name, update_modified=False)
            row.attendance, row.shift, row.check_in, row.check_out = attendance.name, assignment.shift_type, in_time, out_time
            row.hours, row.attendance_status, row.message = hours, status, ''
        sheet.status, sheet.posted_on, sheet.posted_by = 'Posted', now_datetime(), frappe.session.user
        sheet.flags.posting_project_attendance = True
        sheet.save()
        return {'posted': len(plan), 'already_posted': False}


def validate_attendance(doc, method=None):
    """Prevent ordinary/manual marking from bypassing the selected daily WBS."""
    require_installed()
    if doc.docstatus == 2:
        return
    old = doc.get_doc_before_save()
    if old and old.docstatus == 1:
        return
    # Leave/absence records without a work allocation remain ordinary HR records.
    if doc.status in ['On Leave', 'Absent'] and not doc.custom_project_attendance_sheet:
        return
    if not any(doc.get(field) for field in ('custom_project', 'custom_shift_location',
            'custom_parent_wbs', 'custom_wbs', 'custom_project_attendance_sheet')):
        if not uses_project_location(doc.employee, doc.attendance_date):
            return
    if doc.flags.get('aec_flexible_allocation') is _FLEX:
        _can_allocate()
        if doc.shift or not doc.custom_project_attendance_sheet:
            fail('Allocate flexible punches from a Project Attendance Sheet.')
        context = location_context(doc.custom_shift_location)
    else:
        assignment = assignment_for(doc.employee, doc.attendance_date)
        context = location_context(assignment.shift_location)
        if doc.shift and doc.shift != assignment.shift_type:
            fail('Attendance shift does not match the employee assignment.')
    if doc.custom_shift_location != context.location or doc.custom_project != context.project:
        fail('Select the assigned Project Shift Location and its Project before marking attendance.')
    if doc.custom_parent_wbs != context.parent_wbs or not doc.custom_wbs:
        fail('Select the Project parent and one child Manpower WBS before marking attendance.')
    validate_child(doc.custom_wbs, context)
    frappe.db.get_value('Employee', doc.employee, 'name', for_update=True)
    existing = frappe.db.sql('SELECT name FROM `tabAttendance` WHERE employee=%s AND attendance_date=%s AND docstatus<2 AND name!=%s FOR UPDATE',
                             (doc.employee, doc.attendance_date, doc.name or ''))
    if existing:
        fail('Attendance already exists for this employee and day. A day cannot be split.')


def retire_supervisor_sheet(doc, method=None):
    old = doc.get_doc_before_save()
    if old and old.status == 'Posted':
        return  # Existing controller already protects posted record content.
    fail('Use Project Attendance Sheet: load existing check-ins, select one child Manpower WBS per employee and post Attendance.')


@frappe.whitelist(methods=['POST'])
def retired_supervisor_post(sheet_name):
    frappe.throw(_('Use Project Attendance Sheet. The old screen must not create duplicate Employee Checkin records.'))
