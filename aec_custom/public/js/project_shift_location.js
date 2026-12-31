frappe.ui.form.on('Shift Location', {
    async custom_project(frm) {
        if (!frm.doc.custom_project) {
            await frm.set_value({custom_parent_wbs: '', custom_project_title: '', location_name: ''});
            return;
        }
        const response = await frappe.call({method: 'aec_custom.project_flow.get_project_context',
            args: {project: frm.doc.custom_project}});
        const value = response.message;
        await frm.set_value({custom_parent_wbs: value.parent_wbs,
            custom_project_title: value.project_title, location_name: value.project});
    },
    refresh(frm) {
        frm.set_intro(__('One Project has one location and one parent WBS. The location uses the Project identifier as its name.'));
    }
});
