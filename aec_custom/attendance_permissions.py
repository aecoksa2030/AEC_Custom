"""Additional row-scope denials for the dedicated attendance-poster role."""
import frappe

ROLE = 'Project Attendance Poster'


def scoped(user):
    roles = frappe.get_roles(user)
    return (user != 'Administrator'
            and ROLE in roles and not {'System Manager', 'HR Manager'}.intersection(roles))


def employees_for(user):
    # Use normal Employee list rules, including existing hierarchy/User Permissions.
    return set(frappe.get_list('Employee', fields=['name'], pluck='name', user=user, limit_page_length=0))


def sheet_permission(doc, ptype=None, user=None, debug=False):
    user = user or frappe.session.user
    if not scoped(user):
        return True  # Extra hook can deny only; normal role/User Permissions still apply.
    permitted = employees_for(user)
    return all(row.employee in permitted for row in doc.get('employees', []) if row.employee)


def sheet_query(user=None):
    user = user or frappe.session.user
    if not scoped(user):
        return ''
    permitted = employees_for(user)
    allowed = ','.join(frappe.db.escape(name) for name in sorted(permitted)) or "''"
    return '''NOT EXISTS (SELECT 1 FROM `tabProject Attendance Employee` scope_row
        WHERE scope_row.parent=`tabProject Attendance Sheet`.name
          AND scope_row.parenttype='Project Attendance Sheet'
          AND COALESCE(scope_row.employee,'')!=''
          AND scope_row.employee NOT IN (''' + allowed + '))'


def attendance_permission(doc, ptype=None, user=None, debug=False):
    user = user or frappe.session.user
    if not scoped(user) or ptype not in ('create', 'write', 'submit'):
        return True
    # The new role authorizes posting from a permitted draft sheet, not editing history.
    name = doc.get('custom_project_attendance_sheet')
    if not name:
        return False
    sheet = frappe.get_doc('Project Attendance Sheet', name)
    if sheet.status != 'Draft' or not frappe.has_permission(sheet.doctype, 'write', doc=sheet, user=user):
        return False
    if (doc.get('custom_project') != sheet.project
            or doc.get('custom_shift_location') != sheet.shift_location
            or doc.get('custom_parent_wbs') != sheet.parent_wbs):
        return False
    return any(row.employee == doc.employee and row.wbs and row.wbs == doc.get('custom_wbs')
               for row in sheet.employees)
