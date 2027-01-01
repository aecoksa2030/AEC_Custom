const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const code = fs.readFileSync(path.join(__dirname,
    '../aec_custom/aec_custom/doctype/project_attendance_sheet/project_attendance_sheet.js'), 'utf8');
function screen(status = 'Draft') {
    const view = {requests: [], messages: []};
    const frappe = {
        ui: {
            form: {on(name, methods) { view.methods = methods; }},
            Dialog: class {
                constructor(options) { view.dialog = options; }
                show() { view.visible = true; }
                hide() { view.visible = false; }
            }
        },
        model: {sync(value) { view.synced = value; }},
        msgprint(message) { view.messages.push(message); }
    };
    const frm = view.frm = {
        doc: {sheet_date:'2026-04-06', shift_location:'P', status, employees:[{employee:'already-selected'}]},
        set_intro() {}, disable_save() {}, refresh() {}, dirty() {view.dirty = true;},
        add_custom_button(label, fn) {view.open = fn;},
        async call(name, args) {
            view.requests.push([name,args]);
            if (name === 'pending_employees') return {message:[
                {name:'already-selected',employee_name:'Existing'},
                {name:'DEMO',employee_name:'Synthetic Employee'}
            ]};
            return {message:{name:'new sheet'}};
        }
    };
    vm.runInNewContext(code, {frappe, __:x=>x});
    view.methods.refresh(frm);
    return view;
}

test('HR chooses the employees to allocate, without automatic selection', async () => {
    const ui = screen();
    await ui.open();
    assert.equal(ui.requests.length,1);
    assert.equal(ui.dialog.fields[0].get_data('').length,1);
    assert.equal(ui.dialog.fields[0].get_data('synthetic')[0].value,'DEMO');
    await ui.dialog.primary_action({employees:['DEMO']});
    assert.equal(ui.requests[1][0],'load_checkins');
    assert.equal(ui.requests[1][1].selected,'["DEMO"]');
    assert.ok(ui.synced && ui.dirty && !ui.visible);
});

test('stale project selection cannot allocate rows', async () => {
    const ui = screen();
    await ui.open();
    ui.frm.doc.shift_location = 'Changed';
    await ui.dialog.primary_action({employees:['DEMO']});
    assert.equal(ui.requests.length,1);
    assert.equal(ui.messages.length,1);
});

test('posted sheets cannot add unallocated employees', () => {
    assert.equal(screen('Posted').open,undefined);
});
