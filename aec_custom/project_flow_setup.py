import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter


def setup_flexible_workday():
    create_custom_fields({
        'Employee Checkin': [dict(fieldname='custom_wbs_work_date', label='WBS Workday for HR Allocation',
            fieldtype='Date', insert_after='custom_shift_location', module='Aec Custom',
            read_only=1, no_copy=1, search_index=1, description='Set only for verified flexible self-service punches.')]
    }, update=False)


def setup_fields():
    def link(name, label, options, after, **kw):
        return dict(fieldname=name, label=label, fieldtype='Link', options=options,
                    insert_after=after, module='Aec Custom', **kw)
    create_custom_fields({
        'Shift Location': [
            link('custom_project', 'Project', 'Project', 'location_name', reqd=1, unique=1, in_list_view=1),
            dict(fieldname='custom_project_title', label='Project Name', fieldtype='Data',
                 insert_after='custom_project', read_only=1, module='Aec Custom'),
            link('custom_parent_wbs', 'Parent WBS', 'WBS', 'custom_project_title', read_only=1),
        ],
        'Employee Checkin': [
            link('custom_project', 'Project at Check-in', 'Project', 'shift', read_only=1),
            link('custom_shift_location', 'Project Shift Location', 'Shift Location', 'custom_project', read_only=1),
        ],
        'Attendance': [
            link('custom_project', 'Project', 'Project', 'shift', read_only=1),
            link('custom_shift_location', 'Project Shift Location', 'Shift Location', 'custom_project', read_only=1),
            link('custom_parent_wbs', 'Parent WBS', 'WBS', 'custom_shift_location', read_only=1),
            link('custom_wbs', 'Daily Manpower WBS', 'WBS', 'custom_parent_wbs', read_only=1, in_list_view=1),
            link('custom_project_attendance_sheet', 'Project Attendance Sheet', 'Project Attendance Sheet', 'custom_wbs', read_only=1),
        ],
    }, update=True)
    setup_flexible_workday()
    # Retire selectors and their stale values without deleting historical column data.
    for dt in ['Shift Assignment Tool', 'Shift Assignment']:
        for fieldname in ['custom_project', 'custom_wbs']:
            name = frappe.db.exists('Custom Field', {'dt': dt, 'fieldname': fieldname})
            if name:
                field = frappe.get_doc('Custom Field', name)
                field.update(dict(hidden=1, read_only=1, reqd=0, mandatory_depends_on='', depends_on='',
                                  description='Retired assignment allocation. Historical values retained; use Project Attendance Sheet.'))
                field.save()
    make_property_setter('Shift Location', 'location_name', 'read_only', 1, 'Check')
    make_property_setter('Shift Location', None, 'quick_entry', 0, 'Check')
    frappe.clear_cache()
