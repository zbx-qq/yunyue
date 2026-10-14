'use strict';
const $ = id => document.getElementById(id);
const labels = {queue_id:'队列 ID',task_id:'任务 ID',request_id:'request_id',temp_email:'目标邮箱',bm_code:'BM账号',busine_name:'BM名称',execution_reason:'执行原因',status:'任务状态',phase:'执行阶段',result_status:'业务结果',report_status:'回传状态',report_attempts:'回传尝试',retry_count:'执行重试',created_at:'入队时间',updated_at:'更新时间',receipt_id:'receipt_id',received_at:'接收时间'};
const states = {pending:'待执行',processing:'执行中',success:'成功',failed:'失败',needs_review:'待核查',not_ready:'未生成结果',reported:'已送达'};
const errors = {};
let kind = 'tasks', page = 1, total = 0, tableVersion = 0, tableController, overviewBusy = false;
let query = '', status = '', report = '';
const formatDate = value => value ? new Date(value).toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}) : '—';
const formatReceived = value => value ? formatDate(value) : '无接收记录';
function node(tag, text, className) { const el=document.createElement(tag); if(text!==undefined) el.textContent=String(text??'—'); if(className) el.className=className; return el; }
function updateError(){const messages=Object.values(errors).filter(Boolean); $('error-banner').hidden=!messages.length; $('error-banner').textContent=messages.join('；');}
async function getJSON(url, signal){const response=await fetch(url,{signal,cache:'no-store'});if(!response.ok)throw new Error('页面数据暂不可用');return response.json();}
function markLive(ok,text){$('live-dot').className='dot '+(ok?'':'bad');$('live-label').textContent=text;}
async function loadOverview(){
  if(overviewBusy)return;overviewBusy=true;const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),8000);
  try{
    const data=await getJSON('/api/overview',controller.signal), components=data.components||{};
    const fresh=data.checked_at && Date.now()-Date.parse(data.checked_at)<20000;
    let healthy=!!fresh;
    for(const card of document.querySelectorAll('[data-service]')){
      const key=card.dataset.service, value=components[key], ok=!!(fresh&&value&&value.ok);healthy=healthy&&ok;
      card.classList.toggle('is-bad',!ok);card.querySelector('.service-dot').className='service-dot dot '+(ok?'':'bad');
      card.querySelector('.service-status').textContent=ok?(key==='worker'?'运行中':'正常'):(data.checked_at?'异常 / 未连接':'检查中');
      let detail='尚未取得检查结果';
      if(value){if(key==='supervisor')detail=value.age_seconds===null?'未取得监护心跳':`${value.age_seconds} 秒前写入心跳`;
        else if(key==='worker')detail=value.pid?`进程 PID ${value.pid}`:'未取得消费者进程';
        else detail=value.http_status?`HTTP ${value.http_status} · ${value.elapsed_ms} ms`:'未连接到服务';}
      card.querySelector('.service-detail').textContent=detail;
    }
    markLive(healthy,healthy?'服务运行正常':'有服务需要检查');
    $('checked-at').textContent='检查于 '+formatDate(data.checked_at);
    $('heartbeat-bars').replaceChildren(...(data.history||[]).map(sample=>{const bar=node('span',undefined,'heartbeat-bar '+(sample.ok?'':'bad'));bar.title=formatDate(sample.at)+' · '+(sample.ok?'正常':'异常');return bar;}));
    const d=data.database;
    if(!d.readable){for(const id of ['metric-total','metric-active','metric-success','metric-failure','metric-reports','tasks-count','messages-count'])$(id).textContent='—';$('metric-messages').textContent='推送消息 — 条';$('database-path').textContent=d.path;errors.databaseHealth='数据库暂不可读';errors.health=fresh?'':'健康检查数据尚未更新';markLive(false,'数据库需要检查');return;}
    errors.databaseHealth='';const s=d.states;
    $('metric-total').textContent=d.task_count;$('metric-messages').textContent=`推送消息 ${d.message_count} 条`;
    $('metric-active').textContent=`${s.pending} / ${s.processing}`;$('metric-success').textContent=s.success;
    $('metric-failure').textContent=`${s.failed} / ${s.needs_review}`;$('metric-reports').textContent=d.reports.pending;
    $('database-path').textContent=d.path;$('tasks-count').textContent=d.task_count;$('messages-count').textContent=d.message_count;
    errors.health=fresh?'':'健康检查数据尚未更新';
  }catch(error){markLive(false,'监控连接中断');errors.health='健康数据读取失败，页面上的旧数据仅供参考';}
  finally{clearTimeout(timer);overviewBusy=false;updateError();}
}
function badge(value,reportField=false){return node('span',reportField&&value==='pending'?'待回传':(states[value]||value||'—'),'badge '+(value||''));}
function details(row){$('detail-fields').replaceChildren();for(const [key,value]of Object.entries(row)){let text=value??'—';if(key==='received_at')text=formatReceived(value);else if(key.endsWith('_at'))text=formatDate(value);else if(key==='status'||key==='report_status')text=key==='report_status'&&value==='pending'?'待回传':states[value]||text;else if(key==='result_status')text=value==='1'?'成功':value==='2'?'失败':'未生成结果';$('detail-fields').append(node('dt',labels[key]||key),node('dd',text));}$('detail').showModal();}
function renderTable(rows){
  const columns=kind==='tasks'?['queue_id','task_id','request_id','temp_email','bm_code','busine_name','status','execution_reason','report_status','received_at','updated_at']:['receipt_id','request_id','received_at'];
  $('records-table').classList.toggle('task-table',kind==='tasks');
  $('table-columns').replaceChildren(...[...columns,'detail'].map(key=>node('col',undefined,'column-'+key)));
  const head=node('tr');for(const key of columns)head.append(node('th',labels[key]));head.append(node('th','详情'));$('table-head').replaceChildren(head);
  const body=[];for(const row of rows){const tr=node('tr');for(const key of columns){const td=node('td');if(key==='status'||key==='report_status')td.append(badge(row[key],key==='report_status'));else if(key==='received_at')td.textContent=formatReceived(row[key]);else if(key.endsWith('_at'))td.textContent=formatDate(row[key]);else{td.textContent=String(row[key]??'—');if(key==='request_id'||key==='receipt_id'||key==='temp_email'||key==='bm_code'){td.className=key==='temp_email'?'email-cell':'mono';td.title=td.textContent;}else if(key==='busine_name'){td.className='name-cell';td.title=td.textContent;}else if(key==='execution_reason'){td.className='reason-cell';td.title=td.textContent;}}tr.append(td);}const cell=node('td'),button=node('button','查看','view-button');button.addEventListener('click',()=>details(row));cell.append(button);tr.append(cell);body.push(tr);} $('table-body').replaceChildren(...body);$('empty-state').hidden=rows.length>0;
}
async function loadRows(){
  if(tableController)tableController.abort();tableController=new AbortController();const controller=tableController,version=++tableVersion, timer=setTimeout(()=>controller.abort(),8000);
  const params=new URLSearchParams({page:String(page),page_size:'25',q:query});if(kind==='tasks'){if(status)params.set('status',status);if(report)params.set('report_status',report);}
  try{const data=await getJSON('/api/'+kind+'?'+params,controller.signal);if(version!==tableVersion)return;total=data.total;renderTable(data.items);$('page-info').textContent=`共 ${total} 条 · 每页 25 条`;$('page-number').textContent=`${page} / ${Math.max(1,Math.ceil(total/25))}`;$('previous').disabled=page<=1;$('next').disabled=page*25>=total;errors.database='';}
  catch(error){if(version!==tableVersion)return;errors.database='数据库记录读取失败';$('page-info').textContent='读取失败，请稍后刷新';}
  finally{clearTimeout(timer);if(version===tableVersion)updateError();}
}
function applyFilters(){query=$('search').value.trim();status=$('status-filter').value;report=$('report-filter').value;page=1;loadRows();}
$('filters').addEventListener('submit',event=>{event.preventDefault();applyFilters();});
$('status-filter').addEventListener('change',applyFilters);$('report-filter').addEventListener('change',applyFilters);
function changeTab(next){kind=next;page=1;query='';$('search').value='';$('status-filter').hidden=next==='messages';$('report-filter').hidden=next==='messages';$('search').placeholder=next==='tasks'?'精确查找任务 ID 或 request_id':'精确查找 request_id 或 receipt_id';for(const name of ['tasks','messages']){$('tab-'+name).classList.toggle('active',name===next);$('tab-'+name).setAttribute('aria-selected',String(name===next));}loadRows();}
$('tab-tasks').addEventListener('click',()=>changeTab('tasks'));$('tab-messages').addEventListener('click',()=>changeTab('messages'));
$('previous').addEventListener('click',()=>{if(page>1){page--;loadRows();}});$('next').addEventListener('click',()=>{if(page*25<total){page++;loadRows();}});
$('close-detail').addEventListener('click',()=>$('detail').close());$('refresh').addEventListener('click',()=>{loadOverview();loadRows();});
loadOverview();loadRows();setInterval(()=>{loadOverview();if(!$('detail').open)loadRows();},5000);
