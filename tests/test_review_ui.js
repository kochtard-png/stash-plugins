/* Lightweight route/render smoke tests with mocked Stash PluginApi.
   A running Stash instance is still required for end-to-end UI verification. */
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
let route,render,patches={},values=[],updates=[],effects=[],index=0,request;
const client={mutate:args=>{request=args;return Promise.resolve({data:{runPluginTask:"42",runPluginOperation:args.variables.args.action==="set_review"?{acknowledged:args.variables.args.acknowledged}:{rows:[],matching:0}}});}};
const React={
  Fragment:"fragment",
  createElement:(tag,props,...children)=>({tag,props:props||{},children}),
  useState:initial=>{const i=index++;return [i in values?values[i]:initial,value=>updates.push([i,value])];},
  useEffect:fn=>effects.push(fn)
};
const api={React,libraries:{ReactRouterDOM:{Link:"Link",NavLink:"NavLink"},Apollo:{useApolloClient:()=>client,gql:parts=>parts.join("")}},
  register:{route:(p,r)=>{route=p;render=r;}},patch:{before:(name,fn)=>patches[name]=fn}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../plugins/mediaIntegrity/mediaIntegrity.js"),"utf8"),{window:{PluginApi:api},Intl,Date,console,setTimeout:()=>1,clearTimeout:()=>{}});
assert.equal(route,"/plugin/media-integrity");
assert.ok(patches["MainNavBar.UtilityItems"]);
assert.ok(patches.SettingsToolsSection);
function tree(state){values=state;index=0;updates=[];effects=[];return render();}
function flatten(v){
 if(v==null||typeof v==="boolean")return "";
 if(Array.isArray(v))return v.map(flatten).join(" ");
 if(typeof v==="object")return flatten(v.children);
 return String(v);
}
function nodes(v,tag){
 if(!v||typeof v!=="object")return [];
 if(Array.isArray(v))return v.flatMap(x=>nodes(x,tag));
 return [...(v.tag===tag?[v]:[]),...nodes(v.children,tag)];
}
const base=["full","review","","",1,0,null,true,""];
assert.match(flatten(tree(base)),/Loading checkpoint/);
effects[1]();
assert.equal(request.variables.args.action,"review");
assert.equal(request.variables.args.mode,"full");
assert.match(request.mutation,/runPluginOperation/);
assert.match(flatten(tree(["full","review","","",1,0,{scan:null,rows:[],matching:0,page:1,page_size:50},false,""])),/No results yet/);
const data={scan:{complete:false,started:"2026-12-30T00:00:00Z",roots:["/data"],walk_errors:0,index_complete:true,skipped:0,files:60,flagged:60,size_bytes:1000,checked:60,reused:0,unindexed_media:2,counts:{DECODE_REVIEW:60}},
  rows:[{path:"/data/<test>.mp4",size_bytes:1000,status:"DECODE_REVIEW",kind:"video",detail:"decoder error",checked:"2026-12-30T00:00:00Z",indexed:"yes",reviewable:true,reviewed:false,key:"abcd",token:"token",diagnostic:"dvd_decode",links:[{kind:"scene",id:"123"}]}],
  matching:60,page:1,page_size:50};
let view=tree(["full","review","","",1,0,data,false,""]);
assert.match(flatten(view),/Incomplete — live or interrupted/);
assert.match(flatten(view),/\/data\/<test>\.mp4/);
assert.match(flatten(view),/decoder error/);
assert.equal(nodes(view,"details").filter(n=>n.props.className!=="mi-discovery").length,1);
assert.match(flatten(view),/DVD · decoder diagnostics/);
const review=nodes(view,"button").find(b=>flatten(b)==="Mark reviewed");
assert.ok(review);review.props.onClick();
assert.equal(request.variables.args.action,"set_review");
assert.equal(request.variables.args.acknowledged,true);
assert.equal(request.variables.args.key,"abcd");
assert.equal(nodes(view,"Link")[0].props.to,"/scenes/123");
const next=nodes(view,"button").find(b=>flatten(b)==="Next");
assert.ok(!next.props.disabled);next.props.onClick();
assert.ok(updates.some(update=>update[0]===4&&update[1]===2));
view=tree(["full","unindexed","","",1,0,{scan:{...data.scan,index_complete:false,unindexed_media:null},rows:[],matching:0,page:1,page_size:50},false,""]);
assert.match(flatten(view),/unindexed findings are not available/);
assert.match(flatten(tree(["full","review","","",1,0,null,false,"Operation failed"])),/Operation failed/);
const live={server_time:100,scans:{full:{phase:"checking",active:true,total:20,checked:5,reused:5,remaining:10,flagged:2,checked_bytes:1000,reused_bytes:2000,elapsed:50,eta_seconds:60,current:"/data/test.mp4",current_size:1000,current_started:90}}};
view=tree([...base,"path","",false,"",live,""]);
const progressNode=(function find(v){if(!v||typeof v!=="object")return null;if(Array.isArray(v))return v.map(find).find(Boolean);if(typeof v.tag==="function"&&v.tag.name==="ProgressPanel")return v;return find(v.children);})(view);
assert.ok(progressNode);
const progressView=progressNode.tag(progressNode.props);
assert.match(flatten(progressView),/50.0%/);
assert.match(flatten(progressView),/Checking files/);
assert.match(flatten(progressView),/\/data\/test.mp4/);
assert.equal(nodes(progressView,"progress")[0].props.value,50);
const parallelView=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,parallel_index:true,index_progress:{phase:"running",kind:"image",kind_total:100,counts:{scene:10,image:25},processed:35,elapsed:42,eta_seconds:126}}}}});
assert.match(flatten(parallelView),/Stash index cross-check/);
assert.ok(flatten(parallelView).indexOf("Current media file")<flatten(parallelView).indexOf("Stash index cross-check"));
assert.match(flatten(parallelView),/50.0% of physical inventory/);
assert.equal(nodes(parallelView,"progress")[1].props.value,25);
const cachedView=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,inventory_reused:true,index_reused:true,inventory_at:"2026-12-30T00:00:00Z",index_at:"2026-12-30T01:00:00Z"}}}});
assert.match(flatten(cachedView),/Saved snapshot in use/);
assert.match(flatten(cachedView),/New files or changed Stash associations may be absent/);
const stopPolling=effects[0]();
assert.equal(request.variables.args.action,"progress");
stopPolling();
const submitView=tree([...base,"path","",false,"",null,"","resume_full","both"]);
const queueButton=nodes(submitView,"button").find(b=>flatten(b)==="Queue check");
assert.ok(queueButton);assert.match(flatten(submitView),/Use Intel and NVIDIA together/);queueButton.props.onClick();
assert.match(request.mutation,/runPluginTask/);
assert.equal(request.variables.args.action,"resume_full");
assert.equal(request.variables.args.gpu_mode,"both");
assert.equal(request.variables.args.index_mode,"archive");
const cpuView=tree([...base,"path","",false,"",null,"","full","cpu"]);
assert.match(flatten(cpuView),/Video and audio are decoded in software on the CPU/);
assert.doesNotMatch(flatten(cpuView),/Use Intel and NVIDIA together/);
const freshView=tree([...base,"path","",false,"",null,"","fresh","nvidia"]);
assert.match(flatten(freshView),/Fresh: ignore cached results/);
nodes(freshView,"button").find(b=>flatten(b)==="Queue check").props.onClick();
assert.equal(request.variables.args.action,"fresh");
assert.equal(request.variables.args.gpu_mode,"nvidia");
assert.ok(nodes(tree([...base,"path","",false,"",live,""]),"button").find(b=>flatten(b)==="Queue check").props.disabled);
const noDecode=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,action:"full",gpu_requested:[],checked:0,reused:10,index_mode:"archive"}}}});
assert.match(flatten(noDecode),/Video decoder requested: CPU only/);
assert.match(flatten(noDecode),/No newly completed media checks/);
const tripleView=tree([...base,"path","",false,"",null,"","fresh","all"]);
assert.match(flatten(tripleView),/3 video workers selected/);
assert.match(flatten(tripleView),/CPU \+ Intel \+ NVIDIA/);
const options=nodes(tripleView,"input").filter(n=>n.props["aria-label"]?.endsWith("video worker"));
assert.equal(options.length,3);
assert.ok(options.every(n=>n.props.checked));
options.find(n=>n.props["aria-label"]==="CPU video worker").props.onChange({target:{checked:false}});
assert.ok(updates.some(update=>update[0]===16&&update[1]==="both"));
nodes(tripleView,"button").find(b=>flatten(b)==="Queue check").props.onClick();
assert.equal(request.variables.args.gpu_mode,"all");
const cpuGpuView=tree([...base,"path","",false,"",null,"","full","cpu_nvidia"]);
assert.match(flatten(cpuGpuView),/2 video workers selected/);
const quickView=tree([...base,"path","",false,"",null,"","quick","both"]);
const quickButton=nodes(quickView,"button").find(b=>flatten(b)==="Queue check");
quickButton.props.onClick();
assert.equal(request.variables.args.gpu_mode,"cpu");
const archiveView=tree([...base,"path","",false,"",null,"","fresh","all",false,"","","archive",50,"",[],null,"",true]);
assert.match(flatten(archiveView),/Extra CPU worker: checks archives first/);
assert.ok(nodes(archiveView,"input").find(n=>n.props["aria-label"]==="ZIP-priority CPU worker").props.checked);
nodes(archiveView,"button").find(b=>flatten(b)==="Queue check").props.onClick();
assert.equal(request.variables.args.archive_worker,true);
assert.equal(request.variables.args.gpu_mode,"all");
const physicalView=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,index_mode:"archive",index_progress:{phase:"running",kind:"file",kind_total:100,total:100,counts:{file:25},processed:25,unique_paths:25,archive_paths:10,elapsed:12}}}}});
assert.match(flatten(physicalView),/Physical Stash files/);
assert.match(flatten(physicalView),/ZIP \/ CBZ file records/);
assert.match(flatten(physicalView),/Unique indexed paths/);
const workerView=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,gpu_requested:["intel","nvidia"],gpu_mode:["intel","nvidia"],gpu_active:{nvidia:{path:"/data/test.mp4",size:2000000000,started:80,stage:"fallback",stage_started:90,updated:99,unit:"seconds",done:30,total:60,speed:3,reason:"Invalid output format"}}}}}});
const workerNode=(function find(v){if(!v||typeof v!=="object")return null;if(Array.isArray(v))return v.map(find).find(Boolean);if(typeof v.tag==="function"&&v.tag.name==="WorkerPanel")return v;return find(v.children);})(workerView);
assert.ok(workerNode);
const worker=workerNode.tag(workerNode.props);
assert.match(flatten(worker),/CPU fallback/);
assert.match(flatten(worker),/2.00 GB/);
assert.match(flatten(worker),/50.0%/);
assert.match(flatten(worker),/Invalid output format/);
assert.equal(nodes(worker,"progress")[0].props.value,50);
const perfView=progressNode.tag({...progressNode.props,snapshot:{...live,scans:{full:{...live.scans.full,
  intel_backend:"qsv",resident:true,gpu_requested:["intel"],gpu_mode:["intel"],
  throughput:{current_bps:1000000,recent_bps:2000000,average_bps:3000000,work_bytes:5000000},
  throughput_workers:{intel:{files:2,bytes:4000000,current_bps:null,recent_bps:2000000,average_bps:3000000}}}}}});
assert.match(flatten(perfView),/Combined worker throughput/);
assert.match(flatten(perfView),/2.0 MB\/s/);
const idleNode=(function find(v){if(!v||typeof v!=="object")return null;if(Array.isArray(v))return v.map(find).find(Boolean);if(typeof v.tag==="function"&&v.tag.name==="WorkerPanel")return v;return find(v.children);})(perfView);
assert.match(flatten(idleNode.tag(idleNode.props)),/Intel QSV.*Idle/);
assert.match(flatten(idleNode.tag(idleNode.props)),/Scan avg/);
const qsvView=tree([...base,"path","",false,"",null,"","fresh","all",false,"","","archive",50,"",[],null,"",true,"qsv",true]);
assert.ok(nodes(qsvView,"select").find(n=>n.props["aria-label"]==="Intel backend"));
assert.ok(nodes(qsvView,"input").find(n=>n.props["aria-label"]==="Experimental GPU-resident frames").props.checked);
nodes(qsvView,"button").find(b=>flatten(b)==="Queue check").props.onClick();
assert.equal(request.variables.args.intel_backend,"qsv");
assert.equal(request.variables.args.resident,true);
const bulkData={...data,scan:{...data.scan,run:"run-1"}};
const bulkView=tree(["full","review","","",1,0,bulkData,false,"","path","",false,"",null,"","full","cpu",false,"","","archive",100,"",[{key:"abcd",token:"token"}],{ack:true,all:false,count:1}]);
const confirm=nodes(bulkView,"button").find(b=>flatten(b)==="Confirm");
assert.ok(confirm);confirm.props.onClick();
assert.equal(request.variables.args.action,"set_reviews");
assert.equal(request.variables.args.items[0].key,"abcd");
const last=nodes(bulkView,"button").find(b=>flatten(b)==="Last");
assert.ok(last);last.props.onClick();
assert.ok(updates.some(update=>update[0]===4&&update[1]===2));
console.log("PASS: review route, navigation patches, operation, empty/partial/error states, indexed link, pagination");
const secondData={...data,scan:{...data.scan,complete:true,tolerant_counts:{PENDING:58,COMPLETE:1,FAILED:1},priority_review:59},
 rows:[{...data.rows[0],second_pass:{result:"COMPLETE",detail:"decoded to end with warnings",checked:"2026-12-31T00:00:00Z"}}]};
view=tree(["full","review","","",1,0,secondData,false,""]);
assert.match(flatten(view),/Tolerant decode completed/);
assert.match(flatten(view),/decoded to end with warnings/);
assert.match(flatten(view),/Priority review/);
const secondButton=nodes(view,"button").find(b=>flatten(b)==="Queue second pass");
assert.ok(secondButton&&!secondButton.props.disabled);
secondButton.props.onClick();
assert.equal(request.variables.args.action,"tolerant_review");
view=tree(["full","review","","",1,0,{...secondData,scan:{...secondData.scan,complete:false}},false,""]);
assert.ok(nodes(view,"button").find(b=>flatten(b)==="Queue second pass").props.disabled);

// Summary scope controls toggle, while status badges combine independently.
const filterData={...data,scan:{...data.scan,counts:{DECODE_REVIEW:10,PROBE_REVIEW:20,READ_OK_UNVERIFIED:30}}};
const filterState=["full","review","","",1,0,filterData,false,""];
view=tree(filterState);
const scopeButton=nodes(view,"button").find(b=>b.props.className?.includes("mi-filter-tile")&&flatten(b).includes("Needs review"));
assert.equal(scopeButton.props["aria-pressed"],true);
scopeButton.props.onClick();
assert.ok(updates.some(x=>x[0]===1&&x[1]==="all"));
view=tree(filterState);
const statusButton=nodes(view,"button").find(b=>b.props.className?.includes("mi-count")&&flatten(b).includes("Decode error"));
assert.equal(statusButton.props["aria-pressed"],false);
statusButton.props.onClick();
const statusUpdate=updates.find(x=>typeof x[1]==="function");
assert.ok(statusUpdate);
const statusIndex=statusUpdate[0];
filterState[statusIndex]=statusUpdate[1]([]);
view=tree(filterState);
assert.equal(nodes(view,"button").find(b=>b.props.className?.includes("mi-count")&&flatten(b).includes("Decode error")).props["aria-pressed"],true);
nodes(view,"button").find(b=>b.props.className?.includes("mi-count")&&flatten(b).includes("Probe error")).props.onClick();
const nextStatuses=updates.find(x=>x[0]===statusIndex)[1](filterState[statusIndex]);
assert.equal(nextStatuses.join(","),"DECODE_REVIEW,PROBE_REVIEW");
filterState[statusIndex]=nextStatuses;
view=tree(filterState);
effects[1]();
assert.equal(request.variables.args.filter,"review");
assert.equal(request.variables.args.statuses.join(","),"DECODE_REVIEW,PROBE_REVIEW");
nodes(view,"button").find(b=>b.props.className?.includes("mi-count")&&flatten(b).includes("Decode error")).props.onClick();
assert.equal(updates.find(x=>x[0]===statusIndex)[1](nextStatuses).join(","),"PROBE_REVIEW");
filterState[1]="all";view=tree(filterState);
const hide=nodes(view,"label").find(n=>flatten(n)===" Hide reviewed"||flatten(n)==="Hide reviewed");
assert.ok(hide);nodes(hide,"input")[0].props.onChange({target:{checked:true}});
const hideIndex=updates.find(x=>x[1]===true)[0];filterState[hideIndex]=true;
view=tree(filterState);effects[1]();assert.equal(request.variables.args.hide_reviewed,true);
console.log("PASS: scope tile toggles, independent status multi-select, and hide-reviewed filter");
