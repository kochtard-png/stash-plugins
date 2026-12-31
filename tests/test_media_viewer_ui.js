/* Verify the viewer's exact-file lookup and fallback route with a mocked Stash UI. */
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
let calls=[],effects=[],updates=[],i=0,lookup,details;
const client={
  mutate:async args=>{calls.push(args.variables.args);return {data:{runPluginOperation:details(args.variables.args)}};},
  query:async args=>{calls.push(args.variables);return {data:lookup};}
};
const React={Fragment:"fragment",createElement:(tag,props,...children)=>({tag,props:props||{},children}),
  useState:initial=>[initial,((index)=>v=>updates.push([index,v]))(i++)],useEffect:fn=>effects.push(fn)};
const window={location:{origin:"http://stash:9999"},PluginApi:{React,libraries:{ReactRouterDOM:{Link:"Link",NavLink:"NavLink"},Apollo:{useApolloClient:()=>client,gql:parts=>parts.join("")}},
  register:{route:()=>{}},patch:{before:()=>{}}}};
const src=fs.readFileSync(path.join(__dirname,"../plugins/mediaIntegrity/mediaIntegrity.js"),"utf8").replace("api.register.route(route,Results);","window.test={verifiedMedia,ReviewViewer};api.register.route(route,Results);");
vm.runInNewContext(src,{window,URL,Intl,Date,console,document:{addEventListener(){},removeEventListener(){}},setTimeout,clearTimeout});
const {verifiedMedia,ReviewViewer}=window.test;
const row={kind:"video",path:"/data/test.mp4",key:"abcd",token:"test",status:"DECODE_REVIEW"};
const scene={id:"123",files:[{path:row.path}],paths:{stream:"http://stash:9999/scene/123/stream?token=a"}};
assert.equal(verifiedMedia({findScenes:{scenes:[scene]}},row,window.location.origin).objectPath,"/scenes/123");
assert.equal(verifiedMedia({findScenes:{scenes:[{...scene,files:[{path:row.path},{path:"/data/other.mp4"}]}]}},row,window.location.origin),null);
assert.equal(verifiedMedia({findScenes:{scenes:[{...scene,files:[{path:"/data/NOT-test.mp4"}]}]}},row,window.location.origin),null);
assert.equal(verifiedMedia({findScenes:{scenes:[{...scene,paths:{stream:"https://not-stash.example/scene/123/stream"}}]}},row,window.location.origin),null);

async function viewer(row,data,fn){
  lookup=data;details=fn;i=0;calls=[];effects=[];updates=[];
  ReviewViewer({row,mode:"full",client,onClose(){},onReview(){},mutating:false});
  const cleanup=effects[0]();
  await new Promise(r=>setImmediate(r));
  cleanup();
}
(async()=>{
  await viewer(row,{findScenes:{scenes:[scene]}},()=>({available:true}));
  assert.equal(calls.length,2);
  assert.ok(updates.some(([i,v])=>i===1&&v?.src.includes("/scene/123/stream")));
  await viewer(row,{findScenes:{scenes:[]}},()=>({available:true,desktop_path:"Z:/test.mp4"}));
  assert.equal(calls.length,2);
  assert.ok(updates.some(([i,v])=>i===3&&v.includes("desktop path")));
  await viewer({...row,kind:"image",path:"/data/test.jpg"},{findImages:{images:[]}},a=>a.include_image?{available:true,mime:"image/png",base64:"iVBORw0KGgo="}:{available:true});
  assert.equal(calls.length,3);
  assert.ok(updates.some(([i,v])=>i===1&&v?.src.startsWith("data:image/png;base64,")));
  await viewer(row,{},()=>({available:false,message:"File changed"}));
  assert.equal(calls.length,1);
  assert.ok(updates.some(([i,v])=>i===3&&v==="File changed"));
  console.log("PASS: exact native media lookup, multi-file & foreign origin rejection, image and desktop fallbacks, changed-file guard");
})().catch(err=>{console.error(err);process.exitCode=1;});
