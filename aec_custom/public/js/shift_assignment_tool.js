frappe.ui.form.on('Shift Assignment Tool', {
    refresh(frm) {
        frm.set_df_property('action', 'options', ['Assign Shift']);
        frm.set_df_property('shift_location', 'reqd', 1);
        frm.set_query('shift_location', () => ({filters: {custom_project: ['is', 'set']}}));
        frm.set_intro(__('Assign employees to the Project Shift Location. Up to 100 employees per batch. Daily WBS is selected later in Project Attendance Sheet.'));
    }
});
