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
        if (frm.doc.shift_location && frm.doc.sheet_date) {
            frm.add_custom_button(__('Add unallocated check-ins'), () => add_unallocated(frm));
        }
    }
});

async function add_unallocated(frm) {
    const site = frm.doc.shift_location, day = frm.doc.sheet_date;
    const {message: rows} = await frm.call('pending_employees');
    const prior = new Set((frm.doc.employees || []).map(row => row.employee));
    const choices = (rows || []).filter(row => !prior.has(row.name));
    if (!choices.length) {
        frappe.msgprint(__('No additional unallocated check-ins for this workday.'));
        return;
    }
    const dialog = new frappe.ui.Dialog({
        title: __('Choose employees for this project'),
        fields: [{fieldname: 'employees', fieldtype: 'MultiSelectList', label: __('Employees'),
            get_data(txt) {
                const query = (txt || '').toLowerCase();
                return choices.filter(r => [r.name, r.employee_name].join(' ').toLowerCase().includes(query))
                    .map(r => ({value: r.name, description: r.employee_name}));
            }}],
        primary_action_label: __('Add to sheet'),
        async primary_action(values) {
            if (site !== frm.doc.shift_location || day !== frm.doc.sheet_date || !values.employees?.length) {
                frappe.msgprint(__('Check the project, date and employee selection.'));
                return;
            }
            const {message} = await frm.call('load_checkins', {selected: JSON.stringify(values.employees)});
            if (message) {
                frappe.model.sync(message);
                frm.refresh();
                frm.dirty();
                dialog.hide();
            }
        }
    });
    dialog.show();
}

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
    frappe.confirm(__('Confirm the project, WBS and hours for every listed employee. Flexible workdays will post as Present using only completed pairs. Submit attendance?'), async () => {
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
    frm.trigger('refresh');
}
