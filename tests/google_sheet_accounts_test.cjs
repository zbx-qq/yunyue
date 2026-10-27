// Isolated Apps Script services; no Google calls or real spreadsheet writes.
const fs = require('node:fs'), vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
let passed = 0;
function fixture() {
  const rows = [
    ['email','password','name','ip','status','accountId','adsPower编号','完成时间','Page','cookies'],
    ['one@example.invalid','fixture-password','Example User','proxy.invalid:443:u:p','NEW','12345678901234567890','','','','private-cookie'],
    ['done@example.invalid','private-done','Done User','private-proxy','DONE','','','','','done-cookie'],
    ['existing@example.invalid','private-existing','Existing User','private-existing-proxy','NEW','','2057','','','existing-cookie']
  ];
  const state = {writes:0, locked:false, busy:false, fail:false, errors:[], sheetOpens:0, onRead:null};
  const owned = ['adspower编号','adspowerid','完成时间','完成日期','page','主页创建结果','accountid'];
  const sheet = {
    getLastColumn:()=>rows[0].length,
    getLastRow:()=>rows.length,
    getParent:()=>({getSpreadsheetTimeZone:()=> 'Asia/Shanghai'}),
    getRange(r,c,h,w) {
      return {
        getDisplayValues:()=>{
          if(state.onRead)state.onRead(r,c,h,w);
          return rows.slice(r-1,r-1+h).map(row=>Array.from({length:w},(_,i)=>row[c-1+i])
            .map(value=>value && value.fixtureDate ? value.fixtureDate : String(value ?? '')));
        },
        setNumberFormat(format) {
          assert(h===1 && w===1);
          if (String(rows[0][c-1]).trim().toLowerCase()==='accountid') {assert.equal(format,'@'); return;}
          assert(['完成时间','完成日期'].includes(String(rows[0][c-1]).trim().toLowerCase()));
          assert.equal(format,'yyyy"年"m"月"d"日"');
        },
        setValues(values) {
          assert.equal(state.locked,true); assert(r>=2 && h===1);
          for(let i=0;i<w;i++)assert(owned.includes(String(rows[0][c-1+i]).trim().toLowerCase()),'Unrelated column overwritten');
          if(state.fail)throw Error('fixture-write-error');
          state.writes++;
          for(let i=0;i<w;i++)rows[r-1][c-1+i]=values[0][i];
        }
      };
    }
  };
  const context={
    Utilities:{
      parseDate:(date,zone,format)=>{
        assert.equal(zone,'Asia/Shanghai');assert.equal(format,'yyyy-MM-dd');
        const parts=date.split('-');return {fixtureDate:parts[0]+'年'+Number(parts[1])+'月'+Number(parts[2])+'日'};
      }
    },
    PropertiesService:{getScriptProperties:()=>({getProperty:()=> 'fixture-token'})},
    SpreadsheetApp:{openById:()=>{state.sheetOpens++;return {getSheetByName:()=>sheet};},flush:()=>{}},
    LockService:{getScriptLock:()=>({tryLock:()=>{state.locked=!state.busy;return state.locked;},releaseLock:()=>{state.locked=false;}})},
    ContentService:{MimeType:{JSON:'json'},createTextOutput:text=>({setMimeType:()=>text})},
    console:{error:value=>state.errors.push(String(value))}
  };
  vm.createContext(context);vm.runInContext(source,context);
  const call=data=>JSON.parse(context.doPost({postData:{contents:JSON.stringify({token:'fixture-token',...data})}}));
  const schema=()=>call({action:'read',limit:1});
  const update=(number,more={})=>call({action:'update',email:'one@example.invalid',
    updates:{adsPowerId:number,completed_on:'2026-10-19'},...more});
  const index=header=>rows[0].indexOf(header);
  const get=(header,row=1)=>rows[row][index(header)];
  const set=(header,value,row=1)=>{rows[row][index(header)]=value;};
  const reorder=headers=>{
    const positions=headers.map(h=>index(h));
    rows.splice(0,rows.length,...rows.map(row=>positions.map(i=>row[i])));
  };
  return {rows,state,call,schema,update,index,get,set,reorder};
}
function test(name,fn){try{fn();passed++;}catch(error){error.message=name+': '+error.message;throw error;}}

test('ordinary read exposes the new ID but hides credentials and cookies',()=>{
  const f=fixture(),r=f.call({action:'read'});
  assert.equal(r.success,true);assert.equal(r.rows.length,3);assert.equal(r.apiVersion,'v5');
  assert.equal(r.rows[0].ad_account_id,'12345678901234567890');
  for(const secret of ['fixture-password','proxy.invalid','private-cookie','private-done'])assert(!JSON.stringify(r).includes(secret));
});
test('ordinary read reports mapped columns without changing the v5 protocol',()=>{
  const f=fixture(),r=f.schema();
  assert.equal(r.success,true);assert.equal(r.columns.ad_account_id,6);assert.equal(r.columns.adsPowerId,7);
  assert.equal(r.columns.completed_on,8);assert.equal(r.columns.page_creation_result,9);
  assert.equal(r.apiVersion,'v5');assert.equal(f.state.writes,0);
});
test('candidate uses G serial, not a populated F ad ID',()=>{
  const f=fixture(),r=f.call({action:'read_pending'});
  assert.equal(r.total,1);assert.equal(r.rows[0].email_password,'fixture-password');
  assert.equal(r.rows[0].proxy,'proxy.invalid:443:u:p');assert(!JSON.stringify(r).includes('private-done'));
});
test('filters before pagination',()=>{
  const f=fixture();f.rows.push(['two@example.invalid','fixture2','Second User','proxy:80::','NEW','','','','','']);
  const r=f.call({action:'read_pending',offset:1,limit:1});
  assert.equal(r.total,2);assert.equal(r.rows[0].email,'two@example.invalid');assert.equal(r.hasMore,false);
});
test('candidate duplicate even against a noncandidate stops the scan',()=>{
  const f=fixture();f.rows[2][0]=' ONE@example.invalid ';
  assert.equal(f.call({action:'read_pending'}).error_code,'duplicate_email');assert.equal(f.state.writes,0);
});
test('current G:H write is idempotent and preserves F/I/J/status',()=>{
  const f=fixture(),before=f.rows[1].slice();
  assert.equal(f.update('2058').success,true);
  assert.equal(f.get('adsPower编号'),'2058');assert.equal(f.get('完成时间').fixtureDate,'2026年10月19日');
  for(const header of ['email','password','name','ip','status','accountId','Page','cookies'])
    assert.equal(f.get(header),before[f.index(header)]);
  assert.equal(f.update('2058').success,true);assert.equal(f.state.writes,1);
  assert.equal(f.update('2059').error_code,'number_conflict');assert.equal(f.state.writes,1);
});
test('date conflict writes nothing',()=>{
  const f=fixture();f.set('完成时间','2026年10月18日');
  assert.equal(f.update('2058').error_code,'date_conflict');assert.equal(f.state.writes,0);assert.equal(f.get('adsPower编号'),'');
});
test('missing date can be filled without changing the original number',()=>{
  const f=fixture();f.set('adsPower编号','2058');
  assert.equal(f.update('2058').success,true);assert.equal(f.get('完成时间').fixtureDate,'2026年10月19日');
});
test('date must be an actual ISO calendar day',()=>{
  for(const value of [undefined,'','2026-02-30','2026-10-20T12:00:00','2026年10月20日']){
    const f=fixture();assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:value}}).success,false);
    assert.equal(f.state.writes,0);
  }
  assert.equal(fixture().update('2058',{updates:{adsPowerId:'2058',completed_on:'2024-02-29'}}).success,true);
});
test('status, ad IDs, cookies and arbitrary fields cannot be written',()=>{
  for(const field of ['status','ad_account_id','accountId','cookies','unknown']){
    const f=fixture();const updates={adsPowerId:'2058',completed_on:'2026-10-19',[field]:'private-value'};
    assert.equal(f.update('2058',{updates}).error_code,'invalid_fields');assert.equal(f.state.writes,0);
  }
});
test('sorting does not change email targeting',()=>{
  const f=fixture();[f.rows[1],f.rows[3]]=[f.rows[3],f.rows[1]];
  assert.equal(f.update('2058',{rowNumber:2,email:' ONE@EXAMPLE.INVALID '}).row.rowNumber,4);
  assert.equal(f.get('adsPower编号',1),'2057');assert.equal(f.get('adsPower编号',3),'2058');
});
test('missing and duplicate target emails never write',()=>{
  const f=fixture();assert.equal(f.update('2058',{email:'missing@example.invalid'}).error_code,'email_not_found');
  f.rows.push([...f.rows[1]]);assert.equal(f.update('2058').error_code,'duplicate_email');assert.equal(f.state.writes,0);
});
test('only positive numeric serial strings are accepted',()=>{
  for(const value of [2058,'env-one','','0','000','=2058','２０５８']){
    const f=fixture();assert.equal(f.update(value).success,false);assert.equal(f.state.writes,0);
  }
});
test('authentication and unknown actions fail before sheet access',()=>{
  const f=fixture();
  assert.equal(f.call({action:'read_pending',token:'wrong'}).error_code,'unauthorized');
  assert.equal(f.call({action:'delete'}).error_code,'unsupported_action');
  assert.equal(f.state.sheetOpens,0);assert.equal(f.state.writes,0);
});
test('busy and unexpected write failures do not leak request data',()=>{
  const f=fixture();f.state.busy=true;assert.equal(f.update('2058').error_code,'busy');
  f.state.busy=false;f.state.fail=true;const r=f.update('2058');
  assert.equal(r.error_code,'internal');assert.equal(f.state.locked,false);
  assert(!JSON.stringify(r).includes('fixture-write-error'));assert(f.state.errors[0].includes('fixture-write-error'));
});
test('refused Page writes G:H:I without touching F/J/status',()=>{
  const f=fixture(),id=f.get('accountId'),cookie=f.get('cookies'),status=f.get('status');
  const updates={adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'};
  assert.equal(f.update('2058',{updates}).success,true);assert.equal(f.get('Page'),'无法创建主页');
  assert.equal(f.get('accountId'),id);assert.equal(f.get('cookies'),cookie);assert.equal(f.get('status'),status);
  assert.equal(f.update('2058',{updates}).success,true);assert.equal(f.state.writes,1);
});
test('Page conflicts are detected before either number or date is written',()=>{
  const f=fixture();f.set('Page','unrelated');
  assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'}}).error_code,'page_result_conflict');
  assert.equal(f.state.writes,0);assert.equal(f.get('adsPower编号'),'');
});
test('only the fixed refused Page message is accepted',()=>{
  const f=fixture();assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'=formula'}}).error_code,'invalid_page_result');
  assert.equal(f.state.writes,0);
});
test('missing Page header never creates or renames an unrelated column',()=>{
  const f=fixture();f.rows[0][f.index('Page')]='Other';
  assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'}}).error_code,'sheet_schema');
  assert.equal(f.state.writes,0);assert(f.rows[0].includes('Other'));
});
test('known Page and date header aliases preserve names',()=>{
  const f=fixture();f.rows[0][f.index('Page')]='主页创建结果';f.rows[0][f.index('完成时间')]='完成日期';
  assert.equal(f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'}}).success,true);
  assert.equal(f.get('主页创建结果'),'无法创建主页');
});
test('legacy layout still works after removal of the optional ad ID column',()=>{
  const f=fixture();const i=f.index('accountId');f.rows.forEach(row=>row.splice(i,1));
  const r=f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'}});
  assert.equal(r.success,true);assert.equal(r.columns.ad_account_id,null);assert.equal(r.columns.adsPowerId,6);
  assert.equal(f.get('Page'),'无法创建主页');
});
test('reordered and interleaved columns never overwrite unrelated cells',()=>{
  const f=fixture();
  f.reorder(['Page','email','adsPower编号','accountId','完成时间','cookies','status','password','ip','name']);
  const id=f.get('accountId'),cookie=f.get('cookies'),password=f.get('password');
  const r=f.update('2058',{updates:{adsPowerId:'2058',completed_on:'2026-10-19',page_creation_result:'无法创建主页'}});
  assert.equal(r.success,true);assert.equal(r.columns.adsPowerId,3);assert.equal(r.columns.completed_on,5);
  assert.equal(f.get('accountId'),id);assert.equal(f.get('cookies'),cookie);assert.equal(f.get('password'),password);
  assert.equal(f.get('Page'),'无法创建主页');assert.equal(f.state.writes,3);
});
test('missing or ambiguous required headers and duplicate optional aliases reject all access',()=>{
  for(const change of [f=>{f.rows[0][f.index('adsPower编号')]='unknown';},
                       f=>{f.rows[0].push('AdsPowerId');},
                       f=>{f.rows[0].push('广告账户ID');}]){
    const f=fixture();change(f);
    assert.equal(f.call({action:'read_pending'}).error_code,'sheet_schema');
    assert.equal(f.update('2058').error_code,'sheet_schema');assert.equal(f.state.writes,0);
  }
});
test('the unchanged v5 update request writes the shifted result columns',()=>{
  const f=fixture();const r=f.call({action:'update',email:'one@example.invalid',
    updates:{adsPowerId:'2058',completed_on:'2026-10-19'}});
  assert.equal(r.success,true);assert.equal(r.apiVersion,'v5');assert.equal(f.get('adsPower编号'),'2058');
  assert.equal(f.get('accountId'),'12345678901234567890');
});
test('a header edit during lookup is detected before data writes',()=>{
  const f=fixture();
  f.state.onRead=(r,c,h,w)=>{if(r===2 && c===1 && w===1)f.rows[0].push('manual edit');};
  assert.equal(f.update('2058').error_code,'schema_changed');assert.equal(f.state.writes,0);
});
test('ad ID writer changes only F and preserves long ID strings',()=>{
  const f=fixture();f.set('adsPower编号','2058');f.set('accountId','');
  const before=f.rows.map(r=>r.slice());const id='12345678901234567890';
  const request={action:'update_ad_id',email:'one@example.invalid',expected_serial:'2058',ad_account_id:id};
  const r=f.call(request);assert.equal(r.success,true);assert.equal(f.get('accountId'),id);
  before[1][5]=id;assert.deepEqual(f.rows,before);assert.deepEqual(r.updatedFields,['ad_account_id']);
  assert.equal(f.call(request).success,true);assert.equal(f.state.writes,1);
});
test('ad ID conflicts and different environments never write',()=>{
  for(const changes of [{expected_serial:'2059'},{ad_account_id:'99999999999'},{ad_account_id:123456789012345}]){
    const f=fixture();f.set('adsPower编号','2058');
    const r=f.call({action:'update_ad_id',email:'one@example.invalid',expected_serial:'2058',ad_account_id:'12345678901234567890',...changes});
    assert.equal(r.success,false);assert.equal(f.state.writes,0);
  }
});
test('ad ID write maps reordered headers and refuses duplicate email',()=>{
  const f=fixture();f.set('adsPower编号','2058');f.set('accountId','');
  f.reorder(['cookies','accountId','email','status','adsPower编号','Page','完成时间','password','name','ip']);
  const r=f.call({action:'update_ad_id',email:'one@example.invalid',expected_serial:'2058',ad_account_id:'123456789012345'});
  assert.equal(r.success,true);assert.equal(f.get('cookies'),'private-cookie');
  f.rows.push(f.rows[1].slice());
  assert.equal(f.call({action:'update_ad_id',email:'one@example.invalid',expected_serial:'2058',ad_account_id:'123456789012345'}).error_code,'duplicate_email');
});
test('single account read filters by normalized email without secrets',()=>{
  const f=fixture(),r=f.call({action:'read',email:' DONE@EXAMPLE.INVALID ',limit:2});
  assert.equal(r.total,1);assert.equal(r.rows[0].email,'done@example.invalid');assert(!JSON.stringify(r).includes('private-done'));
});
test('ad ID delivery does not require an existing serial or completion date',()=>{
  const f=fixture();f.set('accountId','');const before=f.rows.map(r=>r.slice());
  const r=f.call({action:'update_ad_id',email:'one@example.invalid',expected_serial:'',ad_account_id:'123456789012345'});
  assert.equal(r.success,true);before[1][5]='123456789012345';assert.deepEqual(f.rows,before);
  assert.equal(f.get('adsPower编号'),'');assert.equal(f.get('完成时间'),'');
});
test('Page supplement clears old refusal and changes only the Page column',()=>{
  const f=fixture();f.set('adsPower编号','2058');f.set('Page','无法创建主页');const before=f.rows.map(r=>r.slice());
  const request={action:'update_page',email:'one@example.invalid',expected_serial:'2058',expected_page_result:'无法创建主页',page_creation_result:''};
  const result=f.call(request);assert.equal(result.success,true);before[1][8]='';assert.deepEqual(f.rows,before);
  assert.equal(f.call(request).success,true);
});
test('Page supplement rejects wrong serial, duplicate email and conflicting manual Page text',()=>{
  for(const alter of [f=>f.set('adsPower编号','9999'),f=>f.rows.push(f.rows[1].slice()),f=>f.set('Page','manual-note')]){
    const f=fixture();alter(f);const before=f.rows.map(r=>r.slice());
    assert.equal(f.call({action:'update_page',email:'one@example.invalid',expected_serial:'',expected_page_result:'',page_creation_result:'无法创建主页'}).success,false);
    assert.deepEqual(f.rows,before);
  }
});
console.log(JSON.stringify({passed,real_network_requests:0,real_sheet_writes:0}));
