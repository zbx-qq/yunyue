// Isolated Apps Script services; no Google calls or real spreadsheet writes.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
let passed = 0;
function fixture() {
  const rows = [['email','password','name','ip','status','adsPower编号','完成时间'],
    ['one@example.invalid','fixture-password','Example User','proxy.invalid:443:u:p','NEW','',''],
    ['done@example.invalid','private-done','Done User','private-proxy','DONE','',''],
    ['existing@example.invalid','private-existing','Existing User','private-existing-proxy','NEW','2057','']];
  const state = {writes:0, locked:false, busy:false, fail:false, errors:[]};
  const sheet = {
    getLastRow:()=>rows.length,
    getParent:()=>({getSpreadsheetTimeZone:()=> 'Asia/Shanghai'}),
    getRange(r,c,h,w) {
      return {
        getDisplayValues:()=>rows.slice(r-1,r-1+h).map(row=>row.slice(c-1,c-1+w).map(value=>value && value.fixtureDate ? value.fixtureDate : String(value))),
        setNumberFormat(format) {
          assert.deepEqual([c,h,w],[7,1,1]);assert.equal(format,'yyyy"年"m"月"d"日"');
        },
        setValues(values) {
          assert.equal(state.locked,true);
          // Status E is protected: including E in the write reproduces the user's validation failure.
          assert.deepEqual([c,h,w],[6,1,2]);
          if(state.fail)throw Error('fixture-write-error');
          state.writes++;
          rows[r-1][5]=values[0][0];rows[r-1][6]=values[0][1];
        }
      };
    }
  };
  const context={
    Utilities:{parseDate:(date,zone,format)=>{
      assert.equal(zone,'Asia/Shanghai');assert.equal(format,'yyyy-MM-dd');
      const parts=date.split('-');return {fixtureDate:`${parts[0]}年${Number(parts[1])}月${Number(parts[2])}日`};
    }},
    PropertiesService:{getScriptProperties:()=>({getProperty:()=> 'fixture-token'})},
    SpreadsheetApp:{openById:()=>({getSheetByName:()=>sheet}),flush:()=>{}},
    LockService:{getScriptLock:()=>({tryLock:()=>{state.locked=!state.busy;return state.locked;},releaseLock:()=>{state.locked=false;}})},
    ContentService:{MimeType:{JSON:'json'},createTextOutput:text=>({setMimeType:()=>text})},
    console:{error:value=>state.errors.push(String(value))}
  };
  vm.createContext(context);vm.runInContext(source,context);
  const call=data=>JSON.parse(context.doPost({postData:{contents:JSON.stringify({token:'fixture-token',...data})}}));
  const update=(number,more={})=>call({action:'update',email:'one@example.invalid',updates:{adsPowerId:number,completed_on:'2026-10-19'},...more});
  return {rows,state,call,update};
}
function test(name,fn){fn();passed++;}

test('ordinary read still hides password and proxy',()=>{
  const f=fixture(),r=f.call({action:'read'});
  assert.equal(r.success,true);assert.equal(r.rows.length,3);assert.equal(r.apiVersion,'v5');
  assert(!JSON.stringify(r).includes('fixture-password'));assert(!JSON.stringify(r).includes('proxy.invalid'));
});
test('pending exposes required fields only for NEW without number',()=>{
  const f=fixture(),r=f.call({action:'read_pending'});
  assert.equal(r.total,1);assert.equal(r.rows[0].email_password,'fixture-password');
  assert.equal(r.rows[0].proxy,'proxy.invalid:443:u:p');assert(!JSON.stringify(r).includes('private-done'));
});
test('filters before pagination and returns every candidate',()=>{
  const f=fixture();
  f.rows.push(['two@example.invalid','fixture2','Second User','proxy:80::','NEW','','']);
  const r=f.call({action:'read_pending',offset:1,limit:1});
  assert.equal(r.total,2);assert.equal(r.rows[0].email,'two@example.invalid');assert.equal(r.hasMore,false);
});
test('candidate duplicate even against noncandidate rejects the scan',()=>{
  const f=fixture();f.rows[2][0]=' ONE@example.invalid ';
  const r=f.call({action:'read_pending'});assert.equal(r.success,false);assert.equal(r.error_code,'duplicate_email');
  assert(!JSON.stringify(r).includes('fixture-password'));
});
test('update F:G, remains idempotent, never touches status or other fields',()=>{
  const f=fixture(),before=f.rows[1].slice(0,5);
  assert.equal(f.update('2058').success,true);assert.deepEqual(f.rows[1].slice(0,5),before);
  assert.equal(f.rows[1][6].fixtureDate,'2026年10月19日');
  assert.equal(f.update('2058').row.completed_on,'2026-10-19');
  assert.equal(f.update('2058').success,true);assert.equal(f.state.writes,1);
  assert.equal(f.update('2059').error_code,'number_conflict');assert.equal(f.state.writes,1);
});
test('date conflict never overwrites either field',()=>{
  const f=fixture();f.rows[1][6]='2026年10月18日';
  assert.equal(f.update('2058').error_code,'date_conflict');
  assert.equal(f.state.writes,0);assert.equal(f.rows[1][5],'');assert.equal(f.rows[1][6],'2026年10月18日');
});
test('number already written can safely complete its missing date',()=>{
  const f=fixture();f.rows[1][5]='2058';
  assert.equal(f.update('2058').success,true);assert.equal(f.rows[1][6].fixtureDate,'2026年10月19日');
});
test('date is required and must be an actual ISO calendar day',()=>{
  for(const value of [undefined,'','2026-02-30','2026-10-20T12:00:00','2026年10月20日']){
    const f=fixture();const r=f.update('2058',{updates:{adsPowerId:'2058',completed_on:value}});
    assert.equal(r.success,false);assert.equal(f.state.writes,0);
  }
  const f=fixture();assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2024-02-29'}}).success,true);
});
test('cannot write status even alongside a valid number',()=>{
  const f=fixture();const r=f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',status:'DONE'}});
  assert.equal(r.success,false);assert.equal(f.state.writes,0);
});
test('sorting and stale row number cannot change email targeting',()=>{
  const f=fixture();[f.rows[1],f.rows[3]]=[f.rows[3],f.rows[1]];
  assert.equal(f.update('2058',{rowNumber:2,email:' ONE@EXAMPLE.INVALID '}).row.rowNumber,4);
  assert.equal(f.rows[1][5],'2057');assert.equal(f.rows[3][5],'2058');
});
test('missing and duplicated email never writes',()=>{
  const f=fixture();assert.equal(f.update('2058',{email:'missing@example.invalid'}).error_code,'email_not_found');
  f.rows.push([...f.rows[1]]);assert.equal(f.update('2058').error_code,'duplicate_email');assert.equal(f.state.writes,0);
});
test('only positive numeric strings accepted',()=>{
  for(const value of [2058,'env-one','','0','000','=2058','２０５８']){
    const f=fixture();assert.equal(f.update(value).success,false);assert.equal(f.state.writes,0);
  }
});
test('authentication and unknown action fail before data access',()=>{
  const f=fixture();assert.equal(f.call({action:'read_pending',token:'wrong'}).error_code,'unauthorized');
  assert.equal(f.call({action:'delete'}).error_code,'unsupported_action');assert.equal(f.state.writes,0);
});
test('busy and unexpected write failures do not leak inputs',()=>{
  const f=fixture();f.state.busy=true;assert.equal(f.update('2058').error_code,'busy');
  f.state.busy=false;f.state.fail=true;const r=f.update('2058');
  assert.equal(r.error_code,'internal');assert.equal(f.state.locked,false);
  assert(!JSON.stringify(r).includes('fixture-write-error'));assert(f.state.errors[0].includes('fixture-write-error'));
});
console.log(JSON.stringify({passed,real_network_requests:0,real_sheet_writes:0}));
