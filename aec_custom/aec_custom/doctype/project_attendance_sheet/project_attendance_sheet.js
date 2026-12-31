frappe.ui.form.on('Project Attendance Sheet', {
    setup(frm) {
        frm.set_query('wbs', 'employees', () => ({query: 'aec_custom.project_flow.child_wbs_query',
            filters: {location: frm.doc.shift_location}}));
        frm.set_query('shift_location', () => ({filters: {custom_project: ['is', 'set']}}));
    },
    shift_location(frm) { clear_project_rows(frm); },
    sheet_date(frm) { clear_project_rows(frm); },
    load_employee_checkins(frm) { return load_project_checkins(frm); },
    post_daily_attendance(frm) { return post_project_attendance(frm); },
    refresh(frm) {
        frm.set_intro(__('Select the Project location and workday, load check-ins, then choose one child Manpower WBS for each employee. Each day has one WBS. Existing punches are retained.'));
        if (frm.doc.status === 'Posted') {
            frm.disable_save();
            return;
        }
    }
});

async function load_project_checkins(frm) {
    if (!frm.doc.shift_location || !frm.doc.sheet_date) {
        frappe.msgprint(__('Select Shift Location and Sheet Date first.')); return;
    }
    if (frm.doc.employees?.length) {
        const proceed = await new Promise(resolve => frappe.confirm(
            __('Reload employees and check-ins? Existing WBS selections for the same employees will be kept.'),
            () => resolve(true), () => resolve(false)));
        if (!proceed) return;
    }
    const response = await frm.call('load_checkins');
    if (response.message) {
        frappe.model.sync(response.message);
        frm.refresh(); frm.dirty();
    }
}

function post_project_attendance(frm) {
    if (frm.is_new()) { frappe.msgprint(__('Save the sheet before posting.')); return; }
    frappe.confirm(__('Create and submit Attendance for every listed employee using their existing check-ins and selected WBS?'), async () => {
        if (frm.is_dirty()) await frm.save();
        const result = await frm.call('post_attendance');
        await frm.reload_doc();
        frappe.msgprint(__('Attendance posted for {0} employees.', [result.message?.posted || 0]));
    });
}

async function clear_project_rows(frm) {
    if (frm.doc.status === 'Posted') return;
    frm.clear_table('employees'); frm.refresh_field('employees');
    const location = frm.doc.shift_location;
    await frm.set_value({project: '', parent_wbs: ''});
    if (location) {
        const values = await frappe.db.get_value('Shift Location', location, ['custom_project', 'custom_parent_wbs']);
        if (frm.doc.shift_location === location) await frm.set_value({
            project: values.message?.custom_project || '', parent_wbs: values.message?.custom_parent_wbs || ''});
    }
}
