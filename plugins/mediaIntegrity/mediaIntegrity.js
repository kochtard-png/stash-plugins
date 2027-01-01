/* Results and review acknowledgements via Stash plugin API. */
(() => {
  "use strict";
  const api = window.PluginApi;
  if (!api?.register?.route || !api?.React || !api?.libraries?.Apollo) return;
  const React = api.React;
  const h = React.createElement;
  const {useState, useEffect} = React;
  const {Link, NavLink} = api.libraries.ReactRouterDOM;
  const {useApolloClient, gql} = api.libraries.Apollo;
  const route = "/plugin/media-integrity";
  const operation = gql`mutation IntegrityReview($args: Map) {
    runPluginOperation(plugin_id: "mediaIntegrity", args: $args)
  }`;
  const queueTask = gql`mutation IntegritySubmit($args: Map, $description: String) {
    runPluginTask(plugin_id: "mediaIntegrity", description: $description, args_map: $args)
  }`;
  const mediaScene = gql`query IntegrityScene($path: String!) {
    findScenes(scene_filter:{path:{value:$path,modifier:EQUALS}},filter:{per_page:20}) {
      scenes { id files { path } paths { stream } }
    }
  }`;
  const mediaImage = gql`query IntegrityImage($path: String!) {
    findImages(image_filter:{path:{value:$path,modifier:EQUALS}},filter:{per_page:20}) {
      images { id visual_files { ... on ImageFile { path } ... on VideoFile { path } } paths { image } }
    }
  }`;
  function verifiedMedia(data,row,origin) {
    const video=row.kind==="video";
    const entries=video?data?.findScenes?.scenes:data?.findImages?.images;
    for(const item of entries??[]){
      const files=video?item.files:item.visual_files;
      // Native Stash endpoints serve the primary file. A multi-file object
      // is deliberately not auto-selected; we cannot prove which file is primary.
      if(files?.length!==1||files[0]?.path!==row.path||!/^\d+$/.test(String(item.id)))continue;
      const kind=video?"scene":"image", endpoint=video?"stream":"image";
      const raw=item.paths?.[endpoint];
      if(!raw)continue;
      try{
        const url=new URL(raw,origin);
        if(url.origin!==origin||!url.pathname.endsWith("/"+kind+"/"+item.id+"/"+endpoint))continue;
        return {src:url.href,objectPath:"/"+kind+"s/"+item.id,source:"Stash original file"};
      }catch(_){}
    }
    return null;
  }
  function ReviewViewer({row,mode,client,onClose,onReview,mutating}) {
    const [info,setInfo]=useState(null);
    const [media,setMedia]=useState(null);
    const [busy,setBusy]=useState(true);
    const [message,setMessage]=useState("");
    const [zoom,setZoom]=useState(false);
    const [copyStatus,setCopyStatus]=useState("");
    useEffect(()=>{
      let active=true;
      async function load(){
        try{
          const args={action:"review_media",mode,key:row.key,token:row.token,include_image:false};
          const response=await client.mutate({mutation:operation,variables:{args},fetchPolicy:"no-cache"});
          const details=response.data?.runPluginOperation;
          if(!active)return;
          if(!details)throw new Error("Media review is unavailable");
          setInfo(details);
          if(!details.available){setMessage(details.message||"File unavailable");return;}
          let native=null;
          try{
            const response=await client.query({query:row.kind==="video"?mediaScene:mediaImage,variables:{path:row.path},fetchPolicy:"no-cache"});
            native=verifiedMedia(response.data,row,window.location.origin);
          }catch(_){}
          if(!active)return;
          if(native){setMedia(native);return;}
          if(row.kind==="image"){
            const response=await client.mutate({mutation:operation,variables:{args:{...args,include_image:true}},fetchPolicy:"no-cache"});
            if(!active)return;
            const original=response.data?.runPluginOperation;
            if(original?.available&&["image/png","image/jpeg","image/gif","image/webp","image/bmp"].includes(original.mime)&&typeof original.base64==="string"){
              setMedia({src:"data:"+original.mime+";base64,"+original.base64,source:"Original image — detected file format"});
              return;
            }
            setMessage(original?.message||"No browser preview is available for this image.");
          }else setMessage("No matching single-file Stash scene was found. Open the desktop path in your player.");
        }catch(err){if(active)setMessage(err.message||"Unable to open media");}
        finally{if(active)setBusy(false);}
      }
      load();
      const close=e=>{if(e.key==="Escape"){e.preventDefault();onClose();}};
      document.addEventListener("keydown",close);
      return()=>{active=false;document.removeEventListener("keydown",close);};
    },[client,mode,row.key,row.token]);
    const originalImage=async()=>{
      setBusy(true);setMessage("");
      try{
        const response=await client.mutate({mutation:operation,variables:{args:{action:"review_media",mode,key:row.key,token:row.token,include_image:true}},fetchPolicy:"no-cache"});
        const original=response.data?.runPluginOperation;
        if(original?.available&&["image/png","image/jpeg","image/gif","image/webp","image/bmp"].includes(original.mime)&&typeof original.base64==="string"){
          setMedia({src:"data:"+original.mime+";base64,"+original.base64,source:"Original image — detected file format",objectPath:media?.objectPath});
        }else setMessage(original?.message||"Original image preview unavailable.");
      }catch(err){setMessage(err.message||"Original image preview failed.");}
      finally{setBusy(false);}
    };
    const copy=async()=>{
      const value=info?.desktop_path||row.path;
      try{await navigator.clipboard.writeText(value);setCopyStatus("Copied.");}
      catch(_){setCopyStatus("Select and copy the path below (Ctrl+C).");}
    };
    return h("div",{className:"mi-viewer-overlay",role:"presentation",onClick:e=>{if(e.target===e.currentTarget)onClose();}},
      h("section",{className:"mi-viewer",role:"dialog","aria-modal":true,"aria-label":"Review media"},
        h("header",{className:"mi-viewer-header"},h("h3",null,"Review media"),btn("Close",onClose,false,{autoFocus:true})),
        h("div",{className:"mi-viewer-path"},row.path),
        h("div",{className:"mi-viewer-status"},statusBadge(row.status),row.second_pass?secondBadge(row.second_pass.result,row.kind==="archive"):null),
        busy?h("p",{role:"status"},"Locating original media…"):null,
        message?h("p",{role:"status",className:"mi-progress-error"},message):null,
        media?h("div",{className:"mi-viewer-media"+(zoom?" mi-viewer-zoom":"")},
          row.kind==="video"?h("video",{src:media.src,controls:true,preload:"metadata",onError:()=>setMessage("Browser playback failed. Try the Stash player or desktop fallback.")}):
          h("img",{src:media.src,alt:"Original image for manual integrity review",onError:()=>setMessage("Browser could not display this image. Try the desktop fallback.")})):null,
        h("div",{className:"mi-viewer-tools"},
          media?h("small",null,media.source):null,
          media&&row.kind==="image"?btn(zoom?"Fit image":"Actual size",()=>setZoom(v=>!v)):null,
          media?.objectPath&&row.kind==="image"&&!media.src.startsWith("data:")?btn("Try original image",originalImage,busy):null,
          media?.objectPath?h("a",{href:media.objectPath,target:"_blank",rel:"noopener noreferrer",className:"btn btn-secondary"},"Open in Stash"):null,
          btn(row.reviewed?"Reopen finding":"Mark reviewed",onReview,mutating)),
        h("div",{className:"mi-viewer-fallback"},h("label",null,info?.desktop_path?"Desktop path":"Container path (map to your desktop share)",
          h("input",{className:"form-control",readOnly:true,value:info?.desktop_path||row.path,onFocus:e=>e.target.select()})),
          btn("Copy path",copy),copyStatus?h("small",{role:"status"},copyStatus):null)));
  }
  const actionNames = {
    full:"Full — reuse previous results",fresh:"Full — recheck all files",retry:"Full — retry flagged files",
    quick:"Quick — reuse previous results",resume_full:"Full — resume saved inventory and index",
    resume_quick:"Quick — resume saved inventory and index",
    resume_full_index:"Full — reuse inventory, refresh index",resume_quick_index:"Quick — reuse inventory, refresh index",
    resume_full_files:"Full — refresh inventory, reuse index",resume_quick_files:"Quick — refresh inventory, reuse index",
    reclassify_markers:"Reclassify markers and torrent placeholders",
    resume_index_full:"Resume full scan index only",resume_index_quick:"Resume quick scan index only",
    restart_index_full:"Restart full scan index only",restart_index_quick:"Restart quick scan index only"
  };
  const discoveryNames={refresh:"Refresh both (recommended)",saved:"Reuse both saved snapshots",index:"Reuse file inventory; refresh Stash index",files:"Refresh file inventory; reuse Stash index"};
  const decoderSelections={cpu:["cpu"],intel:["intel"],nvidia:["nvidia"],both:["intel","nvidia"],
    cpu_intel:["cpu","intel"],cpu_nvidia:["cpu","nvidia"],all:["cpu","intel","nvidia"]};
  const decoderHelp={cpu:"Video and audio are decoded in software on the CPU.",intel:"Use the selected Intel backend for video. Unsupported or failed hardware decodes fall back to CPU.",
    nvidia:"Use NVIDIA NVDEC for video. Unsupported or failed hardware decodes fall back to CPU.",
    both:"Use Intel and NVIDIA together, up to one video file per GPU. Unsupported or failed hardware decodes fall back to CPU.",
    cpu_intel:"Use separate CPU and Intel video workers.",cpu_nvidia:"Use separate CPU and NVIDIA video workers.",
    all:"Use three parallel video workers: CPU, Intel and NVIDIA."};
  const indexNames={archive:"Archive-aware — physical Stash files",full:"Full — scene/image objects",scenes:"Scenes only",none:"Filesystem only — no Stash index"};
  const gpuNames={intel:"Intel VAAPI",nvidia:"NVIDIA NVDEC",cpu:"CPU only",both:"Intel + NVIDIA",
    cpu_intel:"CPU + Intel",cpu_nvidia:"CPU + NVIDIA",all:"CPU + Intel + NVIDIA"};
  const decoderName=slot=>slot==="cpu"?"CPU":gpuNames[slot]||slot;
  const selectedNames=slots=>slots.length===1&&slots[0]==="cpu"?"CPU only":slots.map(decoderName).join(" + ");
  const requestedDecoder=state=>Array.isArray(state.video_requested)?selectedNames(state.video_requested):!Array.isArray(state.gpu_requested)?"Not recorded":state.gpu_requested.length?state.gpu_requested.map(decoderName).join(" + "):"CPU only";
  const fmt = new Intl.NumberFormat();
  const labels = {
    DECODE_OK:"Decoded successfully — software", DECODE_OK_VAAPI:"Decoded successfully — Intel", DECODE_OK_CUDA:"Decoded successfully — NVIDIA", DECODE_OK_QSV:"Decoded successfully — Intel QSV", IGNORED_MARKER:"Ignored empty marker", ARCHIVE_CRC_OK:"Archive CRC passed",
    READ_OK_UNVERIFIED:"Readable, not decoded", ZERO_BYTES:"Empty file",
    TORRENT_EMPTY:"Empty torrent placeholder", TORRENT_PARTIAL:"Incomplete torrent download",
    UNREADABLE:"Unreadable", PROBE_REVIEW:"Probe error — review",
    DECODE_REVIEW:"Decode error — review", UNSUPPORTED_MEDIA:"Unsupported media",
    DECODE_TIMEOUT:"Decode timeout", CHANGED:"Changed during check",
    STAT_ERROR:"Filesystem error", MISSING:"Missing file", ARCHIVE_REVIEW:"Archive error — review"
  };
  const secondLabels={COMPLETE:"Tolerant decode completed",FAILED:"Second pass failed",INCONCLUSIVE:"Second pass inconclusive"};
  const secondLabel=(result,archive=false)=>result==="COMPLETE"&&archive?"Archive CRC verified":secondLabels[result]||result;
  const secondBadge=(result,archive=false)=>h("span",{className:"mi-status "+(result==="COMPLETE"?"mi-neutral":"mi-review")},secondLabel(result,archive));
  const good = new Set(["DECODE_OK","DECODE_OK_VAAPI","DECODE_OK_CUDA","DECODE_OK_QSV","ARCHIVE_CRC_OK","READ_OK_UNVERIFIED","IGNORED_MARKER","TORRENT_EMPTY","TORRENT_PARTIAL"]);
  const label = value => labels[value] || value;
  const num = value => fmt.format(value ?? 0);
  const bytes = value => value == null ? "—" : value < 1e3 ? value+" B"
    : value < 1e6 ? (value/1e3).toFixed(1)+" KB"
    : value < 1e9 ? (value/1e6).toFixed(1)+" MB"
    : value < 1e12 ? (value/1e9).toFixed(2)+" GB" : (value/1e12).toFixed(2)+" TB";
  const bps = value => value == null || !Number.isFinite(value) ? "—" : bytes(Math.round(value))+"/s";
  const btn = (title, onClick, disabled=false, extra={}) =>
    h("button",{type:"button",className:"btn btn-secondary",onClick,disabled,...extra},title);
  const tile = (title,value,kind="") => h("div",{className:"mi-tile "+kind},
    h("small",null,title),h("strong",null,value));
  function statusBadge(value) {
    return h("span",{className:"mi-status "+(value==="DECODE_OK"||value==="ARCHIVE_CRC_OK"?"mi-good":good.has(value)?"mi-neutral":"mi-review")},label(value));
  }
  const duration=value=>{
    if(value==null||!Number.isFinite(value))return "—";
    const seconds=Math.max(0,Math.floor(value)), days=Math.floor(seconds/86400), hours=Math.floor(seconds/3600)%24,
      mins=Math.floor(seconds/60)%60, secs=seconds%60;
    return (days?days+"d ":"")+(hours||days?hours+"h ":"")+(mins||hours||days?mins+"m ":"")+(!days&&!hours?secs+"s":"").trimEnd();
  };
  const phases={inventory:"Discovering files",index:"Cross-checking Stash index",checking:"Checking files",waiting_index:"Physical checks finished — waiting for Stash index",
    export:"Exporting reports",done:"Scan complete",incomplete:"Finished — incomplete coverage",interrupted:"Interrupted — resume to continue",paused:"Paused — ready to continue",legacy:"Previous scan"};
  const workerStages={reading:"Reading file",probing:"Probing media",hardware:"Hardware decoding",software:"Software decoding",fallback:"CPU fallback",archive:"Validating archive CRC"};
  function WorkerPanel({slot,job,serverTime,active,stats,intelBackend}) {
    const title=slot==="cpu"?"CPU media worker":slot==="cpu_video"?"CPU video worker":slot==="archive"?"Adaptive worker":slot==="intel"&&intelBackend==="qsv"?"Intel QSV":gpuNames[slot];
    const fullTitle=slot==="archive"?"ZIP-priority adaptive worker":title;
    const throughput=stats?h("div",{className:"mi-worker-stats mi-worker-throughput"},
      tile("File avg",bps(stats.current_bps)),tile("Last 30s",bps(stats.recent_bps)),tile("Scan avg",bps(stats.average_bps))):null;
    if(!job)return h("div",{className:"mi-worker mi-worker-idle mi-worker-"+slot},
      h("div",{className:"mi-progress-phase mi-worker-heading"},h("strong",{title:fullTitle},title),h("span",{className:"mi-status mi-neutral"},active?"Idle":"Finished")),
      h("small",null,num(stats?.files)+" newly checked · "+bytes(stats?.bytes)),throughput);
    const path=job.path||"";
    const slash=path.lastIndexOf("/");
    const folder=slash>=0?path.slice(0,slash+1):"";
    const filename=path.slice(slash+1)||path;
    const stage=job.stage;
    const assignment=slot==="archive"&&job.kind?(job.kind==="archive"?"Archive priority":"Adaptive assignment: "+(fileKindNames[job.kind]||job.kind)):null;
    const status=active?(workerStages[stage]||"Starting — awaiting telemetry"):"Last assigned";
    const compactStatus=active&&slot==="archive"&&job.kind?(stage==="software"?({video:"Video · CPU",image:"Image · CPU",audio:"Audio · CPU"}[job.kind]||status):stage==="archive"?"Archive CRC":status):status;
    const progressKnown=Number.isFinite(job.total)&&job.total>0&&Number.isFinite(job.done);
    const percent=progressKnown?100*Math.min(1,Math.max(0,job.done/job.total)):null;
    const fileElapsed=job.started?duration((active?serverTime:job.updated??job.started)-job.started):"—";
    const stageElapsed=job.stage_started&&job.updated?Math.max(0,job.updated-job.stage_started):null;
    const rate=job.unit==="seconds"?job.speed:job.unit==="bytes"&&stageElapsed>0&&job.done>0?job.done/stageElapsed:null;
    const recent=job.recent_speed??rate;
    const eta=progressKnown&&Number.isFinite(recent)&&recent>0?duration(Math.max(0,job.total-job.done)/recent):"—";
    const progressLabel=job.unit==="bytes"?(stage==="archive"?"Uncompressed bytes: ":"Bytes read: ")+bytes(job.done)+" / "+bytes(job.total):job.unit==="seconds"?"Decoded timestamp: "+duration(job.done)+" / "+duration(job.total):null;
    return h("div",{className:"mi-worker mi-worker-"+slot},
      h("div",{className:"mi-progress-phase mi-worker-heading"},
        h("strong",{title:fullTitle},title),
        h("span",{className:"mi-status "+(stage==="fallback"?"mi-review":stage==="hardware"?"mi-good":"mi-neutral"),title:assignment?status+" · "+assignment:status},compactStatus)),
      h("div",{className:"mi-worker-path",tabIndex:0,role:"group","aria-label":path},
        h("div",{className:"mi-worker-path-folder","aria-hidden":true},folder),
        h("div",{className:"mi-worker-path-name","aria-hidden":true},filename),
        h("div",{className:"mi-worker-full-path","aria-hidden":true},path)),
      h("div",{className:"mi-progress-phase"},h("small",null,"File size: "+bytes(job.size)),percent!==null?h("strong",null,percent.toFixed(1)+"%"):null),
      active?h("progress",{className:"mi-scan-bar",max:100,...(percent===null?{}:{value:percent}),"aria-label":(slot==="cpu"?"CPU media":slot==="cpu_video"?"CPU video":slot==="archive"?"ZIP-priority":gpuNames[slot])+" file stage progress"}):null,
      progressLabel?h("small",null,progressLabel):null,
      h("div",{className:"mi-worker-stats mi-worker-stage-stats"},
        tile("File elapsed",fileElapsed),tile("Stage ETA",eta),
        tile("Stage avg",rate>0?(job.unit==="seconds"?rate.toFixed(1)+"×":bps(rate)):"—"),
        tile("Stage last 30s",recent!=null?(job.unit==="seconds"?recent.toFixed(1)+"×":bps(recent)):"—")),
      throughput,h("small",null,stats?num(stats.files)+" newly checked · "+bytes(stats.bytes):""),
      job.reason?h("details",{className:"mi-worker-reason"},h("summary",null,stage==="fallback"?"CPU fallback reason":"Decoder retry reason"),h("div",null,job.reason)):null);
  }
  const fileKindNames={video:"Videos",archive:"Archives (ZIP / CBZ)",image:"Images",audio:"Audio",other:"Other files"};
  function FileTypePanel({types,known,provisional,calculatedAt}) {
    const fields=["found","processed","checked","reused"];
    const sum=Object.fromEntries(fields.map(field=>[field,Object.values(types).some(row=>row[field]==null)?null:Object.values(types).reduce((n,row)=>n+row[field],0)]));
    const count=value=>value==null?"—":num(value);
    const row=(key,label,data,total=false)=>{
      const remaining=data.found==null||data.processed==null?null:Math.max(0,data.found-data.processed);
      const percent=data.found==null?null:data.found===0?(known?100:0):Math.min(100,100*data.processed/data.found);
      return h("tr",{key,className:total?"mi-type-total":undefined},
        h("th",{scope:"row"},label),...fields.map(field=>h("td",{key:field},count(data[field]))),
        h("td",null,count(remaining)),
        h("td",{className:"mi-type-progress"},percent==null?"—":h(React.Fragment,null,h("progress",{value:percent,max:100,"aria-label":label+" processed"}),h("small",null,percent.toFixed(1)+"%"))));
    };
    return h("div",{className:"mi-file-types"},
      h("h4",null,"Files by type"),
      h("div",{className:"mi-type-scroll"},
        h("table",{className:"mi-type-table"},
          h("thead",null,h("tr",null,["File type","Found","Processed","Newly checked","Reused","To do","Progress"].map((name,i)=>h("th",{key:i,scope:"col"},name)))),
          h("tbody",null,...Object.entries(fileKindNames).map(([key,label])=>row(key,label,types[key]??{found:0,processed:0,checked:0,reused:0})),row("total","Total",sum,true)))),
      h("small",{className:"mi-progress-note"},calculatedAt?"Saved checkpoint calculated "+new Date(calculatedAt).toLocaleString()+". Refresh to update. ":"",
        !known?"Discovery still incomplete; found and to-do counts are provisional. ":provisional?"Physical inventory only; additional indexed paths may be added. ":"",
        "Processed includes reused results and flagged files. ZIP/CBZ archives count once, not per member.",
        sum.checked==null?" Older checkpoints do not distinguish newly checked from reused results per type.":""));
  }
  function LegacyFileTypes({client,mode,run,provisional}) {
    const [data,setData]=useState(null);
    const [loading,setLoading]=useState(false);
    const [error,setError]=useState("");
    const load=async()=>{
      if(loading)return;
      setLoading(true);setError("");
      try{
        const response=await client.mutate({mutation:operation,variables:{args:{action:"file_types",mode,run}},fetchPolicy:"no-cache"});
        const result=response.data?.runPluginOperation;
        if(!result||result.run!==run||!result.file_types)throw new Error("No compatible file-type checkpoint; refresh progress.");
        setData(result);
      }catch(err){setError(err.message||"Unable to calculate saved file totals");}
      finally{setLoading(false);}
    };
    return h("div",{className:"mi-file-types"},
      btn(loading?"Calculating file types…":data?"Refresh file-type totals":"Calculate file-type totals",load,loading),
      !data?h("small",{className:"mi-progress-note"},"Older scan: calculate counts from its saved inventory once, without reading files."):null,
      error?h("p",{role:"alert",className:"mi-progress-error"},error):null,
      data?h(FileTypePanel,{types:data.file_types,known:data.total_known,provisional,calculatedAt:data.calculated_at}):null);
  }
  function ProgressPanel({snapshot,mode,error,onSwitch,client}) {
    const state=snapshot?.scans?.[mode];
    const other=mode==="full"?"quick":"full";
    const otherActive=snapshot?.scans?.[other]?.active||snapshot?.scans?.[other]?.index_progress?.active;
    const processed=state?(state.checked??0)+(state.reused??0):0;
    const known=state?.total!=null;
    const percentage=known?(state.total===0?100:Math.min(100,100*processed/state.total)):null;
    const index=state?.index_progress;
    const indexCounts=index?.counts??{};
    const indexKnown=index?.kind_total!=null;
    const indexDone=index?.phase==="done";
    const indexTotal=index?.total;
    const overall=indexTotal!=null?(indexTotal===0?100:Math.min(100,100*index.processed/indexTotal)):null;
    const indexType={scene:"Scenes",image:"Images",file:"Physical Stash files"};
    const scope=state?.index_mode??"full";
    const indexPercent=indexDone?100:indexKnown?(index.kind_total===0?100:Math.min(100,100*(indexCounts[index.kind]??0)/index.kind_total)):null;
    const provisional=state?.parallel_index&&!state?.reconciling;
    const activeJobs={...state?.gpu_active,cpu:state?.cpu_active,cpu_video:state?.cpu_video_active,archive:state?.archive_active};
    const workerSlots=[...new Set([...Object.keys(state?.throughput_workers??{}),...Object.keys(activeJobs).filter(slot=>activeJobs[slot])])];
    const legacy=state?.phase==="legacy";
    const phase=legacy?(state.complete?"Scan complete (previous version)":"Incomplete checkpoint (previous version)"):phases[state?.phase];
    return h("section",{className:"mi-progress-panel","aria-label":"Live scan progress"},
      h("div",{className:"mi-progress-head"},h("h3",null,"Scan progress"),
        h("span",{className:"mi-status "+((state?.active||index?.active)?"mi-good":"mi-neutral")},index?.active&&!state?.active?"Index-only task running":state?.active?(error?"Last known running":"Running"):state?.phase==="paused"?"Paused":state?.phase==="interrupted"?"Stopped":"Latest checkpoint"),
        h("small",null,error?"Refresh failed — showing last known progress":snapshot?"Auto-refresh · 10 seconds":"Connecting…")),
      error?h("p",{role:"alert",className:"mi-progress-error"},error):null,
      otherActive?h("div",{className:"mi-other-scan"},h("span",null,(other==="quick"?"Quick readability":"Full integrity")+" scan is running."),btn("View running scan",()=>onSwitch(other))):null,
      state?.background?h("p",{className:"mi-footnote"},"Background check: Stash tasks can run concurrently; index associations are a snapshot and may require refresh."):null,
      !state?h("p",null,snapshot?"No scan has been started for this mode.":"Waiting for progress…"):
      h(React.Fragment,null,
        h("div",{className:"mi-run-config"},
          h("strong",null,state.active?"Running check settings":"Last check settings"),
          h("dl",{className:"mi-run-config-grid"},
            ...[
              ["Check type",actionNames[state.action]??(mode==="full"?"Full — exact task not recorded":"Quick — exact task not recorded")],
              ["Video decoder requested",mode==="quick"?"Not applicable — readability only":requestedDecoder(state)],
              mode==="full"&&state.video_workers?.length?["Available video workers",selectedNames(state.video_workers)+" ("+state.video_workers.length+")"]:null,
              state.gpu_requested?.includes("intel")?["Intel backend",state.intel_backend==="qsv"?"QSV":"VAAPI"]:null,
              state.gpu_requested?.length?["GPU frame mode",state.resident?"Experimental GPU-resident; download fallback":"Explicit frame download"]:null,
              state.archive_worker?["ZIP-priority adaptive worker","Enabled — adaptive after archives"]:null,
              ["Stash cross-check",state.index_mode?indexNames[scope]:"Not recorded"],
              state.roots?.length?["Scan roots",state.roots.join("; ")]:null
            ].filter(Boolean).map(([label,value])=>h("div",{key:label},h("dt",null,label+":"),h("dd",null,value))))),
        h("h4",{className:"mi-media-heading"},"Media file checks"),
        h("div",{className:"mi-progress-phase"},h("strong",null,state.reconciling&&state.phase==="checking"?"Reconciling indexed-only files":phase||"Unknown phase"),
          percentage!==null?h("strong",null,percentage.toFixed(1)+"%"+(provisional?" of physical inventory":"")):null),
        state.inventory_reused||state.index_reused?h("div",{className:"mi-current"},
          h("strong",null,"Saved snapshot in use"),
          state.inventory_reused?h("div",null,"Filesystem inventory: "+(state.inventory_at?new Date(state.inventory_at).toLocaleString():"saved")):null,
          state.index_reused?h("div",null,"Stash index: "+(state.index_at?new Date(state.index_at).toLocaleString():"saved")):null,
          h("small",null,"New files or changed Stash associations may be absent. Run a normal scan to refresh both.")):null,
        !legacy?h("progress",{className:"mi-scan-bar",max:100,...(percentage!==null?{value:percentage}:state.active?{}:{value:0}),"aria-label":"Files processed"}):null,
        h("div",{className:"mi-progress-stats mi-media-summary"},
          tile(known?(provisional?"Physical files":"Total files"):"Discovered",legacy?"—":num(state.total??state.discovered)),
          tile("Processed",num(processed)),tile("Remaining",state.remaining==null?"—":num(state.remaining)),
          tile("Newly checked",num(state.checked)),tile("Reused",num(state.reused)),
          tile("Flagged",state.flagged==null?"—":num(state.flagged),state.flagged?"mi-warn-tile":""),
          tile("Newly checked file size",bytes(state.checked_bytes)),tile("Reused file size",bytes(state.reused_bytes)),
          tile("Elapsed (scan)",duration(state.elapsed)),tile("Media elapsed",duration(state.media_elapsed)),tile("Media ETA",duration(state.eta_seconds))), 
        state.file_types?h(FileTypePanel,{types:state.file_types,known,provisional}):state.run&&client?h(LegacyFileTypes,{key:mode+":"+state.run,client,mode,run:state.run,provisional}):null,
        processed>0&&state.checked===0?h("p",{className:"mi-progress-note"},"All "+num(state.reused)+" processed files used saved results. No newly completed media checks yet."):null,
        state.current&&!state.cpu_active?h("div",{className:"mi-current"},h("small",null,state.phase==="inventory"?"Enumerating folder":state.active?"Current media file":"Last recorded media path"),
          h("div",null,state.current),state.current_size!=null?h("small",null,bytes(state.current_size)+(state.current_started&&state.active?" · "+duration(snapshot.server_time-state.current_started)+" on this file":"")):null):null,
        (state.gpu_requested?.length||state.video_workers?.length)?h("div",{className:"mi-current"},
          h("strong",null,"Video acceleration: "+(state.gpu_mode?.length?state.gpu_mode.map(g=>g==="intel"&&state.intel_backend==="qsv"?"Intel QSV":gpuNames[g]).join(" + "):state.gpu_requested?.length?"Software fallback":"CPU only")),
          (state.gpu_requested??[]).filter(g=>!state.gpu_mode?.includes(g)).length?h("div",null,"Unavailable: "+state.gpu_requested.filter(g=>!state.gpu_mode?.includes(g)).map(g=>gpuNames[g]).join(", ")):null,
          h("div",null,"New successful direct decodes — Intel: "+num(state.decoder_counts?.intel)+" · NVIDIA: "+num(state.decoder_counts?.nvidia)+" · CPU video: "+num(state.decoder_counts?.cpu_video)+" · Other software: "+num(state.decoder_counts?.software)+" · CPU fallback checks completed: "+num(state.decoder_counts?.fallback)),
          state.archive_worker?h("div",null,"ZIP-priority adaptive worker — CRC passes: "+num(state.decoder_counts?.archive_crc)+" · Video assists: "+num(state.decoder_counts?.adaptive_video??state.decoder_counts?.archive_video)+" · Image assists: "+num(state.decoder_counts?.adaptive_image)+" · Audio assists: "+num(state.decoder_counts?.adaptive_audio)+" · Other assists: "+num(state.decoder_counts?.adaptive_other)):null,
          state.gpu_requested?.length?h("small",null,"Hardware-only passes are not strict software verification."):null):null,
        state.throughput?h("div",{className:"mi-current"},
          h("strong",null,"Combined worker throughput"),
          h("div",{className:"mi-progress-stats"},tile("Active file averages",bps(state.throughput.current_bps)),
            tile("Last 30s",bps(state.throughput.recent_bps)),tile("Scan average",bps(state.throughput.average_bps)),
            tile("Logical work credited",bytes(state.throughput.work_bytes))),
          h("small",null,"Estimated logical file work, not disk I/O. Reused results excluded. Scan averages include worker idle time.")):null,
        workerSlots.length?h("div",{className:"mi-workers"},
          ...workerSlots.map(slot=>h(WorkerPanel,{key:slot,slot,job:activeJobs[slot],serverTime:snapshot.server_time,active:state.active,
            stats:state.throughput_workers?.[slot],intelBackend:state.intel_backend}))):null,
        h("small",{className:"mi-progress-note"},legacy?"Detailed live progress is available from the next scan; existing results are unchanged.":
          "File count includes reused results. Logical throughput credits read and validation stages once per file, including flagged checks. Recent rates use up to 30 seconds. ETA is approximate and accounts for active stage estimates."),
        h("div",{className:"mi-index-scope"},h("strong",null,"Stash index cross-check"),h("small",null,indexNames[scope])),
        index?h("div",{className:"mi-index-progress"},
          h("div",{className:"mi-progress-phase"},h("span",null,"Index progress"),
            h("span",{className:"mi-status "+(indexDone?"mi-good":"mi-neutral")},({running:"Running",done:"Complete",failed:"Incomplete — failed",interrupted:"Interrupted"})[index.phase]||index.phase)),
          index.retry?h("p",{role:"status",className:"mi-progress-note"},"Retry "+index.retry.attempt+"/"+index.retry.max+" · page "+num(index.retry.page)+" · "+index.retry.reason+" · delay "+index.retry.delay+"s"):null,
          index.error?h("p",{role:"alert",className:"mi-progress-error"},index.error):null,
          index.resumed?h("small",null,"Resumed from a saved page checkpoint"):null,
          index.retries?h("small",null,"Total retries: "+num(index.retries)):null,
          index.pending_media>0?h("p",{className:"mi-progress-note"},num(index.pending_media)+" indexed paths have no media result in this scan. Use a fast resume to check them; this task does not read media."):null,
          h("div",{className:"mi-progress-phase"},h("span",null,indexDone?"All queried entries":(indexType[index.kind]??index.kind)+" · "+num(indexCounts[index.kind])+(indexKnown?" / "+num(index.kind_total):" entries")),
            indexPercent!==null?h("strong",null,indexPercent.toFixed(1)+"%"):null),
          h("progress",{className:"mi-scan-bar",max:100,...(indexPercent!=null?{value:indexPercent}:index.phase==="running"?{}:{value:0}),"aria-label":"Stash index progress"}),
          overall!==null&&scope==="full"?h("div",null,
            h("div",{className:"mi-progress-phase"},h("span",null,"Overall object cross-check · "+num(index.processed)+" / "+num(indexTotal)),h("strong",null,overall.toFixed(1)+"%")),
            h("progress",{className:"mi-scan-bar",value:overall,max:100,"aria-label":"Overall Stash index progress"})):null,
          h("div",{className:"mi-progress-stats"},
            ...Object.entries(indexCounts).map(([key,value])=>tile(indexType[key]??key,num(value))),
            tile("Total entries",num(index.processed)),
            index.unique_paths!=null?tile("Unique indexed paths",num(index.unique_paths)):null,
            scope==="archive"&&index.archive_paths!=null?tile("ZIP / CBZ file records",num(index.archive_paths)):null,
            index.indexed_only_paths!=null?tile("Indexed paths absent from inventory",num(index.indexed_only_paths)):null,
            tile("Index elapsed",duration(index.elapsed)),tile("Current type ETA",duration(index.eta_seconds))),
          h("small",{className:"mi-progress-note"},scope==="archive"?"Physical Stash file records only; ZIP member objects are excluded. File records do not imply a scene or image association.":"Index progress counts Stash objects, not files. Indexed-only paths are checked after the physical pass.")):null,
        state.phase==="index"&&!index?h("p",{className:"mi-current"}, "Cross-checked "+num(state.index_entries)+" "+(state.index_kind||"Stash")+" entries"):null));
  }
  function ArchiveMemberPage({client,row}) {
    const [page,setPage]=useState(1);
    const [data,setData]=useState(null);
    const [error,setError]=useState("");
    const [loading,setLoading]=useState(true);
    useEffect(()=>{
      let active=true;
      setLoading(true);setError("");setData(null);
      client.mutate({mutation:operation,variables:{args:{action:"archive_findings",key:row.key,token:row.token,page}},fetchPolicy:"no-cache"})
        .then(response=>{
          if(!active)return;
          const result=response.data?.runPluginOperation;
          if(!result||!Array.isArray(result.rows))throw new Error("Archive results changed; refresh results.");
          setData(result);
        }).catch(err=>{if(active)setError(err.message||"Unable to load member diagnostics");})
        .finally(()=>{if(active)setLoading(false);});
      return()=>{active=false;};
    },[client,row.key,row.token,page]);
    if(error)return h("p",{role:"alert"},error);
    if(loading)return h("p",{role:"status"},"Loading member diagnostics…");
    return h("div",null,
      data?.rows?.map(member=>h("details",{key:member.index},
        h("summary",null,"#"+num(member.index)+" · "+member.name+" · "+(member.result==="FAILED"?"Failed":"Unverified")),
        h("pre",null,member.detail))),
      data&&(page>1||data.has_more)?h("div",{className:"mi-folder-pages"},
        btn("Previous members",()=>setPage(n=>Math.max(1,n-1)),page<=1),
        h("small",null,"Page "+num(page)),
        btn("Next members",()=>setPage(n=>n+1),!data.has_more)):null);
  }
  function ArchiveMemberFindings({client,row}) {
    const [open,setOpen]=useState(false);
    const stats=row.second_pass.archive;
    return h("div",null,
      h("p",null,"Members: "+(stats.total==null?"Unknown":num(stats.total))+" · CRC verified: "+num(stats.passed)+" · Failed: "+num(stats.failed)+" · Unverified: "+num(stats.unverified)),
      stats.failed+stats.unverified>0?h(React.Fragment,null,
        btn(open?"Hide member diagnostics":"Show member diagnostics",()=>setOpen(v=>!v),false,{"aria-expanded":open}),
        open?h(ArchiveMemberPage,{client,row}):null):null);
  }
  function FolderList({client,mode,run,parent="",sort,selected,onSelect}) {
    const [page,setPage]=useState(1);
    const [data,setData]=useState(null);
    const [error,setError]=useState("");
    const [loading,setLoading]=useState(true);
    useEffect(()=>{
      let active=true;
      setLoading(true);setError("");setData(null);
      client.mutate({mutation:operation,variables:{args:{action:"folders",mode,run,folder:parent,page,sort}},fetchPolicy:"no-cache"})
        .then(response=>{
          if(!active)return;
          const result=response.data?.runPluginOperation;
          if(!result||result.run!==run||!Array.isArray(result.rows))throw new Error("Folder results changed; refresh the scan results.");
          setData(result);
        }).catch(err=>{if(active)setError(err.message||"Unable to load folders");})
        .finally(()=>{if(active)setLoading(false);});
      return()=>{active=false;};
    },[client,mode,run,parent,page,sort]);
    if(error)return h("p",{role:"alert",className:"mi-progress-error"},error);
    if(loading)return h("p",{role:"status",className:"mi-folder-loading"},"Loading folder counts…");
    return h("div",{className:"mi-folder-list"},
      !data?.rows?.length?h("p",{className:"mi-folder-loading"},"No subfolders with recorded files."):null,
      data?.rows?.map(folder=>h(FolderNode,{key:folder.key,folder,client,mode,run,sort,selected,onSelect})),
      data&&(page>1||data.has_more)?h("div",{className:"mi-folder-pages"},
        btn("Previous folders",()=>setPage(n=>Math.max(1,n-1)),page<=1),
        h("small",null,"Page "+num(page)),
        btn("Next folders",()=>setPage(n=>n+1),!data.has_more)):null);
  }
  function FolderNode({folder,client,mode,run,sort,selected,onSelect}) {
    const [expanded,setExpanded]=useState(false);
    const active=selected?.key===folder.key;
    const percent=folder.files?100*folder.flagged/folder.files:0;
    return h("div",{className:"mi-folder-node"},
      h("div",{className:"mi-folder-row"+(active?" mi-folder-selected":"")},
        h("div",{className:"mi-folder-name"},
          folder.has_children?h("button",{type:"button",className:"mi-folder-expand","aria-expanded":expanded,"aria-label":(expanded?"Collapse ":"Expand ")+folder.name,onClick:()=>setExpanded(v=>!v)},expanded?"▾":"▸"):h("span",{className:"mi-folder-expand-placeholder"}," "),
          h("button",{type:"button",className:"mi-folder-filter","aria-pressed":active,title:folder.path,onClick:()=>onSelect(folder)},folder.name)),
        h("span",null,num(folder.files)),
        h("span",null,bytes(folder.size_bytes)),
        h("span",{className:folder.flagged?"mi-folder-flagged":""},num(folder.flagged)),
        h("span",{className:folder.pending?"mi-folder-flagged":""},num(folder.pending)),
        h("span",null,percent.toFixed(percent>0&&percent<.1?3:1)+"%"),
        btn(active?"Clear":"Filter",()=>onSelect(folder),false,{"aria-pressed":active})),
      expanded?h("div",{className:"mi-folder-children"},h(FolderList,{client,mode,run,parent:folder.key,sort,selected,onSelect})):null);
  }
  function FolderBrowser({client,mode,run,selected,onSelect}) {
    const [open,setOpen]=useState(false);
    const [revision,setRevision]=useState(0);
    const [sort,setSort]=useState("name");
    return h("div",{className:"mi-groups mi-folder-browser"},
      h("div",{className:"mi-run"},btn(open?"▾ Folder integrity summary":"▸ Folder integrity summary",()=>setOpen(v=>!v),false,{"aria-expanded":open}),
        open?btn("Refresh folder counts",()=>setRevision(v=>v+1)):null,
        open?h("label",null,"Sort folders ",h("select",{className:"form-control",value:sort,onChange:e=>setSort(e.target.value)},
          h("option",{value:"name"},"Name (A–Z)"),h("option",{value:"flagged"},"Most flagged"),h("option",{value:"rate"},"Highest flagged %"))):null),
      open?h(React.Fragment,null,
        h("p",null,"Counts include descendants and only files recorded in the current scan. Expand folders with the arrow; select a folder to filter results. Refresh counts as scanning progresses."),
        h("div",{className:"mi-folder-scroll"},
          h("div",{className:"mi-folder-row mi-folder-heading"},["Folder","Files","Size","Flagged","Unreviewed","Flagged %",""].map((x,i)=>h("span",{key:i},x))),
          h(FolderList,{key:revision+":"+sort,client,mode,run,sort,selected,onSelect}))):null);
  }
  function Results() {
    const client=useApolloClient();
    const [mode,setMode]=useState("full");
    const [filter,setFilter]=useState("review");
    const [draft,setDraft]=useState("");
    const [search,setSearch]=useState("");
    const [page,setPage]=useState(1);
    const [refresh,setRefresh]=useState(0);
    const [data,setData]=useState(null);
    const [loading,setLoading]=useState(false);
    const [error,setError]=useState("");
    const [sort,setSort]=useState("path");
    const [group,setGroup]=useState("");
    const [mutating,setMutating]=useState(false);
    const [actionError,setActionError]=useState("");
    const [live,setLive]=useState(null);
    const [liveError,setLiveError]=useState("");
    const [scanAction,setScanAction]=useState("full");
    const [gpuMode,setGpuMode]=useState("cpu");
    const [submitting,setSubmitting]=useState(false);
    const [submitMessage,setSubmitMessage]=useState("");
    const [submitError,setSubmitError]=useState("");
    const [indexMode,setIndexMode]=useState("archive");
    const [pageSize,setPageSize]=useState(50);
    const [jump,setJump]=useState("");
    const [selected,setSelected]=useState([]);
    const [bulkConfirm,setBulkConfirm]=useState(null);
    const [bulkMessage,setBulkMessage]=useState("");
    const [archiveWorker,setArchiveWorker]=useState(false);
    const [intelBackend,setIntelBackend]=useState("vaapi");
    const [resident,setResident]=useState(false);
    const [viewer,setViewer]=useState(null);
    const [statuses,setStatuses]=useState([]);
    const [hideReviewed,setHideReviewed]=useState(false);
    const [folder,setFolder]=useState(null);
    const [showResults,setShowResults]=useState(false);
    const [backgroundMode,setBackgroundMode]=useState(true);
    const [progressMode,setProgressMode]=useState("full");
    const [stashStatus,setStashStatus]=useState("any");
    const [fileKind,setFileKind]=useState("any");
    const [stashId,setStashId]=useState("");
    const [checkedFrom,setCheckedFrom]=useState("");
    const [checkedTo,setCheckedTo]=useState("");
    const [advancedFilters,setAdvancedFilters]=useState(false);
    const [advancedDraft,setAdvancedDraft]=useState({id:"",from:"",to:""});
    const updateAdvanced=(key,value)=>setAdvancedDraft(old=>({...old,[key]:value}));
    const applyAdvanced=e=>{e.preventDefault();setStashId(advancedDraft.id);setCheckedFrom(advancedDraft.from);setCheckedTo(advancedDraft.to);setPage(1);};
    const extraFilters=stashStatus!=="any"||fileKind!=="any"||!!stashId||!!checkedFrom||!!checkedTo;
    const changeExtra=(setter,value)=>{setter(value);setPage(1);};
    const clearExtra=()=>{setStashStatus("any");setFileKind("any");setStashId("");setCheckedFrom("");setCheckedTo("");setAdvancedDraft({id:"",from:"",to:""});setPage(1);};
    const toggleSort=(first,reverse)=>{setSort(sort===first?reverse:first);setPage(1);};
    const sortable=(title,first,reverse,firstDirection="ascending")=>{
      const direction=sort===first?firstDirection:sort===reverse?(firstDirection==="ascending"?"descending":"ascending"):"none";
      return h("th",{key:title,scope:"col","aria-sort":direction},h("button",{type:"button",className:"mi-sort-heading",onClick:()=>toggleSort(first,reverse),title:"Sort by "+title},
        title,h("span",{"aria-hidden":true},direction==="ascending"?" ↑":direction==="descending"?" ↓":" ↕")));
    };
    const currentMode=Object.keys(live?.scans??{}).find(k=>live.scans[k].active||live.scans[k].index_progress?.active);
    const scanMode=currentMode||progressMode;
    const activeScan=live?.scans?.[currentMode];
    const livePercent=activeScan?.total?Math.min(100,100*((activeScan.checked??0)+(activeScan.reused??0))/activeScan.total):null;
    const indexOnly=/^(resume|restart)_index_(full|quick)$/.test(scanAction);
    const maintenance=scanAction==="reclassify_markers"||indexOnly;
    const fullAction=!maintenance&&!scanAction.includes("quick");
    const reuse=scanAction!=="fresh"&&scanAction!=="retry";
    const checkType=maintenance?scanAction==="reclassify_markers"?"maintenance":scanAction:fullAction?"full":"quick";
    const discovery=scanAction.endsWith("_index")?"index":scanAction.endsWith("_files")?"files":scanAction.startsWith("resume_")?"saved":"refresh";
    const discoveryLabel=d=>indexMode==="none"?(d==="saved"||d==="index"?"Reuse file inventory (no Stash index)":"Refresh file inventory (no Stash index)"):discoveryNames[d];
    const scanRunning=Boolean(live?.background?.active || live?.scans?.full?.active || live?.scans?.quick?.active || live?.scans?.full?.index_progress?.active || live?.scans?.quick?.index_progress?.active);
    const chosenDecoder=fullAction?gpuMode:"cpu";
    const decoderSlots=decoderSelections[chosenDecoder]??decoderSelections.cpu;
    const toggleDecoder=(slot,checked)=>{
      const next=new Set(decoderSlots);
      if(checked)next.add(slot);else next.delete(slot);
      const choice=Object.keys(decoderSelections).find(mode=>decoderSelections[mode].length===next.size&&decoderSelections[mode].every(v=>next.has(v)));
      if(choice)setGpuMode(choice);
    };
    const useArchiveWorker=fullAction&&archiveWorker;
    const selectionSummary=maintenance?actionNames[scanAction]:actionNames[scanAction]+" · "+(fullAction?gpuNames[chosenDecoder].replace("Intel VAAPI",intelBackend==="qsv"?"Intel QSV":"Intel VAAPI"):"No video decoding")+" · "+indexNames[indexMode]+(fullAction&&decoderSlots.includes("intel")?" · Intel "+intelBackend.toUpperCase():"")+(fullAction&&resident&&decoderSlots.some(s=>s!=="cpu")?" · Experimental GPU-resident":"")+(useArchiveWorker?" · ZIP-priority adaptive worker":"");
    const refreshProgress=async()=>{
      const response=await client.mutate({mutation:operation,variables:{args:{action:"progress"}},fetchPolicy:"no-cache"});
      const value=response.data?.runPluginOperation;
      if(!value?.scans)throw new Error("Invalid progress response");
      setLive(value);setLiveError("");
    };
    const backgroundControl=async(action,scanMode)=>{
      if(submitting)return;
      setSubmitting(true);setSubmitError("");
      try{
        const args=scanMode?{action:"start_background",scan_action:"continue_"+scanMode}:{action};
        const response=await client.mutate({mutation:operation,variables:{args}});
        const value=response.data?.runPluginOperation;
        if(scanMode?!value?.background:!value?.requested)throw new Error("Request not confirmed");
        setSubmitMessage(scanMode?"Continuing saved scan — previously completed files will not be revisited.":action==="pause_background"?"Pause requested — saving the checkpoint.":"Stop requested — saving the checkpoint.");
        if(scanMode){setShowResults(false);setProgressMode(scanMode);}
        await refreshProgress();
      }catch(err){setSubmitError(err.message||"Unable to control check");}
      finally{setSubmitting(false);}
    };
    const submitScan=async()=>{
      if(submitting||scanRunning)return;
      setSubmitting(true);setSubmitMessage("");setSubmitError("");
      try {
        const actionName=actionNames[scanAction];
        const gpu=fullAction?gpuMode:"cpu";
        const description="Media Integrity Checker: "+actionName+(!maintenance?" ("+(fullAction?gpuNames[gpu].replace("Intel VAAPI",intelBackend==="qsv"?"Intel QSV":"Intel VAAPI")+(decoderSlots.includes("intel")?" / "+intelBackend.toUpperCase():"")+(resident&&decoderSlots.some(s=>s!=="cpu")?" / GPU-resident":""):"No video decoding")+"; "+indexNames[indexMode]+(useArchiveWorker?"; ZIP-priority adaptive worker":"")+")":"");
        const args={action:scanAction,gpu_mode:gpu,index_mode:indexMode,archive_worker:useArchiveWorker,intel_backend:fullAction?intelBackend:"vaapi",resident:fullAction&&resident&&decoderSlots.some(s=>s!=="cpu")};
        if(backgroundMode&&!maintenance){
          const result=await client.mutate({mutation:operation,variables:{args:{...args,action:"start_background",scan_action:scanAction}}});
          if(!result.data?.runPluginOperation?.background)throw new Error("Background launch not confirmed");
          setSubmitMessage("Background check submitted: "+selectionSummary+".");
          await refreshProgress();
        }else{
          const result=await client.mutate({mutation:queueTask,variables:{args,description}});
          const id=result.data?.runPluginTask;
          if(id==null||id==="")throw new Error("Stash did not return a task ID");
          setSubmitMessage("Last submitted — Stash job "+id+": "+selectionSummary+".");
        }
        if(indexOnly)setProgressMode(scanAction.endsWith("_quick")?"quick":"full");
        else if(!maintenance)setProgressMode(fullAction?"full":"quick");
      }catch(err){setSubmitError(err.message||"Unable to queue check");}
      finally{setSubmitting(false);}
    };
    const submitSecondPass=async()=>{
      if(submitting||scanRunning||!data?.scan?.complete||!data.scan.tolerant_counts?.PENDING)return;
      setSubmitting(true);setSubmitMessage("");setSubmitError("");setActionError("");
      try{
        const result=await client.mutate({mutation:queueTask,variables:{args:{action:"tolerant_review"},description:"Media Integrity Checker: tolerant second pass"}});
        const id=result.data?.runPluginTask;
        if(id==null||id==="")throw new Error("Stash did not return a task ID");
        setSubmitMessage("Last submitted — Stash job "+id+": tolerant second pass. Refresh results to see completed second-pass findings.");
      }catch(err){setActionError(err.message||"Unable to queue second pass");}
      finally{setSubmitting(false);}
    };
    useEffect(()=>{
      let active=true, timer;
      async function poll(){
        try{
          const response=await client.mutate({mutation:operation,variables:{args:{action:"progress"}},fetchPolicy:"no-cache"});
          if(!active)return;
          const value=response.data?.runPluginOperation;
          if(!value?.scans||typeof value.server_time!=="number")throw new Error("Invalid progress response");
          setLive(value);setLiveError("");
        }catch(err){if(active)setLiveError(err.message||"Unable to load progress");}
        finally{if(active)timer=setTimeout(poll,10000);}
      }
      poll();
      return ()=>{active=false;clearTimeout(timer);};
    },[client]);
    const toggleReview=async (row,reviewMode=mode)=>{
      setMutating(true);setActionError("");
      try {
        const response=await client.mutate({mutation:operation,variables:{args:{action:"set_review",mode:reviewMode,key:row.key,token:row.token,acknowledged:!row.reviewed}},fetchPolicy:"no-cache"});
        if(response.data?.runPluginOperation?.acknowledged!==!row.reviewed) throw new Error("Acknowledgement not confirmed");
        setRefresh(v=>v+1);
      } catch(err) {setActionError(err.message||"Unable to save review");}
      finally {setMutating(false);}
    };
    useEffect(()=>{
      if(!showResults){setLoading(false);return;}
      let active=true;
      setLoading(true);setError("");
      client.mutate({mutation:operation,variables:{args:{action:"review",mode,filter,statuses,hide_reviewed:hideReviewed,folder:folder?.key||"",search,page,sort,group,page_size:pageSize,stash_status:stashStatus,file_kind:fileKind,stash_id:stashId,checked_from:checkedFrom,checked_to:checkedTo}},
        fetchPolicy:"no-cache"}).then(result=>{
        if(!active)return;
        const value=result.data?.runPluginOperation;
        if(!value || !Array.isArray(value.rows) || typeof value.matching!=="number")
          throw new Error("Invalid review response");
        setData(value);
      }).catch(err=>{if(active)setError(err.message||"Unable to load results");})
        .finally(()=>{if(active)setLoading(false);});
      return ()=>{active=false;};
    },[client,mode,filter,statuses,hideReviewed,folder,search,page,refresh,sort,group,pageSize,showResults,stashStatus,fileKind,stashId,checkedFrom,checkedTo]);
    useEffect(()=>{setSelected([]);setBulkConfirm(null);setBulkMessage("");},[mode,filter,statuses,hideReviewed,folder,search,group,stashStatus,fileKind,stashId,checkedFrom,checkedTo]);
    const selectRows=(rows,checked)=>{
      const usable=rows.filter(r=>r.reviewable&&r.key&&r.token);
      setSelected(old=>{
        const next=new Map(old.map(r=>[r.key,r]));
        usable.forEach(r=>checked?next.set(r.key,{key:r.key,token:r.token}):next.delete(r.key));
        return Array.from(next.values());
      });
      setBulkConfirm(null);
    };
    const bulkApply=async (acknowledged,allMatching=false,confirmation=null)=>{
      setMutating(true);setActionError("");setBulkMessage("");setBulkConfirm(null);
      let changed=0,stale=0;
      try {
        const requests=allMatching?[{action:"set_matching_reviews",mode,acknowledged,search,statuses,folder:folder?.key||"",expected:confirmation?.count,run:confirmation?.run}]:
          Array.from({length:Math.ceil(selected.length/250)},(_,i)=>({action:"set_reviews",mode,acknowledged,items:selected.slice(i*250,(i+1)*250)}));
        for(const args of requests){
          const response=await client.mutate({mutation:operation,variables:{args},fetchPolicy:"no-cache"});
          const value=response.data?.runPluginOperation;
          if(value?.acknowledged!==acknowledged||typeof value.changed!=="number")throw new Error("Bulk acknowledgement not confirmed");
          changed+=value.changed;stale+=value.stale??0;
        }
        setBulkMessage(num(changed)+(acknowledged?" marked reviewed":" reopened")+(stale?" · "+num(stale)+" changed findings skipped":""));
      }catch(err){setActionError((changed?num(changed)+" already updated. ":"")+(err.message||"Bulk review failed"));}
      finally{setSelected([]);setRefresh(v=>v+1);setMutating(false);}
    };
    const scan=data?.mode&&data.mode!==mode?null:data?.scan;
    const pageNow=data?.page ?? page;
    const pages=Math.max(1,Math.ceil((data?.matching??0)/(data?.page_size??50)));
    const switchMode=value=>{setMode(value);setPage(1);setFilter("review");setGroup("");setStatuses([]);setHideReviewed(false);setFolder(null);};
    const changeMode=e=>switchMode(e.target.value);
    const chooseFolder=value=>{setFolder(old=>old?.key===value?.key?null:value);setPage(1);setGroup("");};
    const clearFolder=()=>{setFolder(null);setPage(1);};
    const chooseScope=value=>{setFilter(value);setGroup("");setPage(1);if(value==="reviewed")setHideReviewed(false);};
    const toggleScope=value=>chooseScope(filter===value?"all":value);
    const changeFilter=e=>{chooseScope(e.target.value);setStatuses([]);};
    const toggleStatus=key=>{setStatuses(old=>old.includes(key)?old.filter(s=>s!==key):[...old,key]);setPage(1);};
    const clearStatuses=()=>{setStatuses([]);setPage(1);};
    const filterTile=(title,count,value,kind="",disabled=false)=>h("button",{
      type:"button",className:"mi-tile mi-filter-tile "+kind+(filter===value?" selected":""),disabled,
      "aria-pressed":filter===value,title:disabled?"Index coverage not complete":filter===value?"Remove this scope filter":"Show "+title.toLowerCase(),
      onClick:()=>{toggleScope(value);if(value==="all"||value==="IGNORED_MARKER"||value==="torrent")clearStatuses();}},h("small",null,title),h("strong",null,count));
    const applySearch=e=>{e.preventDefault();setSearch(draft.trim());setPage(1);};
    const launch=h("section",{className:"mi-progress-panel mi-launch"+(scanRunning?" mi-launch-active":"")},
      !scanRunning?h(React.Fragment,null,
        h("h3",null,"Start a check"),
        ...Object.entries(live?.scans??{}).filter(([,state])=>state.can_continue).map(([scanMode,state])=>h("div",{key:scanMode,className:"mi-launch-summary"},
          h("div",null,h("strong",null,state.phase==="paused"?"Paused checkpoint":"Unfinished checkpoint"),h("div",null,scanMode==="full"?"Full integrity check":"Quick readability check"),
            h("small",null,num((state.checked??0)+(state.reused??0))+" processed. Continue without checking completed paths again; changes and new files require a normal scan.")),
          btn(submitting?"Submitting…":"Continue check",()=>backgroundControl("continue",scanMode),submitting))),
        live?.background?.phase==="failed"?h("p",{role:"alert",className:"mi-progress-error"},live.background.error):null,
        !maintenance?h("label",null,h("input",{type:"checkbox",checked:backgroundMode,onChange:e=>setBackgroundMode(e.target.checked)})," Run in background (leave Stash task queue free)"):null,
        !maintenance&&backgroundMode?h("small",null,"Stash index reflects a point-in-time scan; concurrent catalog changes may require a later index refresh. Automatic tagging is disabled in background mode."):null,
        h("div",{className:"mi-launch-grid"},
          h("label",{className:"mi-launch-field"},"Check type",h("select",{className:"form-control",value:scanAction==="fresh"||scanAction==="retry"?scanAction:checkType,onChange:e=>setScanAction(e.target.value==="maintenance"?"reclassify_markers":e.target.value)},
            h("option",{value:"full"},"Incremental integrity check"),
            h("option",{value:"retry"},"Recheck flagged and changed files"),
            h("option",{value:"fresh"},"Full recheck — every file"),
            h("option",{value:"quick"},"Quick readability check"),
            h("option",{value:"maintenance"},"Maintenance — markers and torrent placeholders"),
            h("option",{value:"resume_index_full"},"Full — resume index only"),
            h("option",{value:"resume_index_quick"},"Quick — resume index only"),
            h("option",{value:"restart_index_full"},"Full — restart index only"),
            h("option",{value:"restart_index_quick"},"Quick — restart index only")),
            h("small",null,indexOnly?(scanAction.startsWith("resume")?"Resume a compatible saved index checkpoint; media results and filesystem inventory stay unchanged. Older checkpoints require a one-time index restart.":"Rebuild Stash index associations from the beginning using the saved scan roots and scope. No file enumeration or media decoding."):maintenance?"Reclassifies saved markers without reading media.":scanAction==="fresh"?"Fresh: ignore cached results and check every file again.":scanAction==="retry"?"Recheck flagged, changed and new files; reuse unchanged passing results.":fullAction?"Decode new, modified and unfinished files; reuse unchanged results.":"Readability only — no media decoding.")),
          !maintenance?h("label",{className:"mi-launch-field"},"Stash cross-check",h("select",{className:"form-control",value:indexMode,onChange:e=> {setIndexMode(e.target.value);if(e.target.value==="none"&&reuse&&!maintenance)setScanAction(discovery==="saved"||discovery==="index"?"resume_"+checkType+"_index":checkType);}},
            Object.entries(indexNames).map(([value,title])=>h("option",{key:value,value},title))),
            h("small",null,indexMode==="archive"?"Archive-aware: one record per physical Stash file; excludes ZIP members and object-level tags/links.":indexMode==="none"?"Filesystem only: no Stash associations or indexed-only missing paths will be checked.":indexMode==="scenes"?"Scenes only: cross-check Stash scenes, not images.":"Full index: cross-check scene and image associations, including archived members.")):null),
        fullAction?h("fieldset",{className:"mi-decoder-select"},
          h("legend",null,"Decoding and workers"),
          h("div",{className:"mi-worker-config"},
            h("div",{className:"mi-worker-choice"},
              h("div",{className:"mi-field-title"},"Video decoding workers"),
              h("div",{className:"mi-decoder-options"},...["cpu","intel","nvidia"].map(slot=>h("label",{key:slot},
                h("input",{type:"checkbox",checked:decoderSlots.includes(slot),disabled:decoderSlots.length===1&&decoderSlots.includes(slot),onChange:e=>toggleDecoder(slot,e.target.checked),"aria-label":decoderName(slot)+" video worker"}),
                decoderName(slot)))),
              h("small",null,decoderSlots.length+" video worker"+(decoderSlots.length===1?"":"s")+" selected. "+decoderHelp[gpuMode]+" Images and audio use software."+(decoderSlots.length>1&&decoderSlots.includes("cpu")?" Hardware failures can add CPU fallback work on top of the dedicated CPU video worker.":""))),
            decoderSlots.includes("intel")?h("label",{className:"mi-launch-field mi-intel-field"},"Intel backend",h("select",{className:"form-control",value:intelBackend,onChange:e=>setIntelBackend(e.target.value),"aria-label":"Intel backend"},
              h("option",{value:"vaapi"},"VAAPI (default)"),h("option",{value:"qsv"},"Quick Sync (QSV)"))):null),
          h("div",{className:"mi-worker-extras"},
            decoderSlots.some(s=>s!=="cpu")?h("div",null,
              h("div",{className:"mi-decoder-options"},h("label",null,h("input",{type:"checkbox",checked:resident,onChange:e=>setResident(e.target.checked),"aria-label":"Experimental GPU-resident frames"}),"Experimental GPU-resident frames")),
              h("small",null,"Hardware frames stay on the GPU; failed attempts retry with explicit download, then CPU. Not yet validated on your hardware.")):null,
            h("div",null,h("div",{className:"mi-decoder-options mi-archive-option"},h("label",null,
              h("input",{type:"checkbox",checked:archiveWorker,onChange:e=>setArchiveWorker(e.target.checked),"aria-label":"ZIP-priority adaptive worker"}),"ZIP-priority adaptive worker")),
              h("small",null,"Extra CPU worker: checks archives first, then assists the least-complete available file type.")))):null,
        !maintenance?h("details",{className:"mi-discovery",open:discovery!=="refresh"?true:undefined},
          h("summary",null,"Advanced: discovery / resume options"),
          h("label",null,"File inventory and Stash index",h("select",{className:"form-control",value:discovery,disabled:!reuse,onChange:e=>{
            const d=e.target.value;
            setScanAction(d==="refresh"?checkType:"resume_"+checkType+(d==="saved"?"":"_"+d));
          }},Object.entries(discoveryNames).filter(([value])=>indexMode!=="none"||value==="refresh"||value==="index"||value===discovery).map(([value])=>h("option",{key:value,value},discoveryLabel(value))))),
          h("small",null,!reuse?"Fresh and retry checks refresh discovery.":indexMode==="none"?"Refresh inventory discovers new files. Reuse inventory skips enumeration; new files may be missed.":"Refresh both discovers new files and updates Stash associations. Reuse snapshots to skip expensive discovery stages; newly added files or changed associations may be missed."),
          (discovery==="saved"||discovery==="files")&&indexMode!=="none"?h("small",null,"A completed index snapshot for this same cross-check mode is required. To change mode, choose refresh Stash index."):null):null,
        h("div",{className:"mi-launch-summary"},
          h("div",null,h("strong",null,backgroundMode&&!maintenance?"Will start in background":"Will queue"),h("div",null,selectionSummary),
            !maintenance?h("small",null,"Discovery: "+discoveryLabel(discovery)):null),
          btn(submitting?"Submitting…":backgroundMode&&!maintenance?"Start check":"Queue check",submitScan,submitting))):null,
      scanRunning?live?.background?.active?h("div",{className:"mi-run"},h("span",null,"Background integrity check — Stash queue remains available."),
        btn("Pause check",()=>backgroundControl("pause_background"),submitting||live.background.phase!=="running"),
        btn("Stop check",()=>backgroundControl("stop_background"),submitting||live.background.phase!=="running")):
        h("p",{role:"status",className:"mi-progress-error"},"A native integrity task is running. Stop it in the Stash task queue before continuing."):null,
      submitMessage?h("p",{role:"status"},submitMessage):null,
      submitError?h("p",{role:"alert",className:"mi-progress-error"},submitError):null);
    const controls=h("div",{className:"mi-controls"},
      h("label",null,"View results for",h("select",{className:"form-control",value:mode,onChange:changeMode},
        h("option",{value:"full"},"Full integrity check"),h("option",{value:"quick"},"Quick readability check"))),
      h("label",null,"Show",h("select",{className:"form-control",value:filter,onChange:changeFilter},
        h("option",{value:"review"},"Needs review — all unreviewed"),mode==="full"?[
          ["priority","Priority review"],["tolerant_pending","Second pass pending"],["tolerant_complete","Second pass completed"],["tolerant_failed","Second pass failed"],["tolerant_inconclusive","Second pass inconclusive"]
        ].map(([value,title])=>h("option",{key:value,value},title)):null,h("option",{value:"flagged"},"All flagged"),h("option",{value:"reviewed"},"Reviewed"),
        h("option",{value:"dvd"},"DVD structure review"),h("option",{value:"timestamp"},"Timestamp diagnostics"),h("option",{value:"all"},"All checked files"),
        h("option",{value:"unindexed"},"Unindexed videos / images"),
        h("option",{value:"IGNORED_MARKER"},"Ignored markers"),h("option",{value:"torrent"},"Torrent placeholders / downloads"))),
      h("label",null,"Stash index",h("select",{className:"form-control",value:stashStatus,onChange:e=>changeExtra(setStashStatus,e.target.value)},
        [["any","Any status"],["found","Found"],["not_indexed","Not indexed"],["unknown","Unknown"],["missing","Missing file"]].map(([v,t])=>h("option",{key:v,value:v},t)))),
      h("label",null,"File type",h("select",{className:"form-control",value:fileKind,onChange:e=>changeExtra(setFileKind,e.target.value)},
        [["any","All types"],["video","Video"],["archive","Archive"],["image","Image"],["audio","Audio"],["other","Other"]].map(([v,t])=>h("option",{key:v,value:v},t)))),
      h("form",{className:"mi-search",onSubmit:applySearch},
        h("label",null,"Find path",h("input",{className:"form-control",value:draft,maxLength:256,placeholder:"Filename or folder",onChange:e=>setDraft(e.target.value)})),
        h("button",{type:"submit",className:"btn btn-secondary"},"Search"),
        (draft||search)?btn("Clear",()=>{setDraft("");setSearch("");setPage(1);}):null),
      h("label",{className:"mi-hide-reviewed"},h("input",{type:"checkbox",checked:filter==="review"||filter==="priority"||hideReviewed,disabled:filter==="review"||filter==="priority"||filter==="reviewed",onChange:e=>{setHideReviewed(e.target.checked);setPage(1);}}),"Hide reviewed"),
      btn(loading?"Loading…":"Refresh",()=>setRefresh(v=>v+1),loading),
      btn("More filters"+(stashId||checkedFrom||checkedTo?" •":""),()=>setAdvancedFilters(v=>!v),false,{"aria-expanded":advancedFilters}),
      extraFilters?btn("Clear filters",clearExtra):null,
      advancedFilters?h("form",{className:"mi-more-filters",onSubmit:applyAdvanced},
        h("label",null,"Stash ID",h("input",{className:"form-control",inputMode:"numeric",value:advancedDraft.id,placeholder:"Exact ID",maxLength:19,onChange:e=>updateAdvanced("id",e.target.value.replace(/[^0-9]/g,""))})),
        h("label",null,"Checked from (UTC)",h("input",{className:"form-control",type:"date",value:advancedDraft.from,max:advancedDraft.to||undefined,onChange:e=>updateAdvanced("from",e.target.value)})),
        h("label",null,"Checked to (UTC)",h("input",{className:"form-control",type:"date",value:advancedDraft.to,min:advancedDraft.from||undefined,onChange:e=>updateAdvanced("to",e.target.value)})),
        h("button",{type:"submit",className:"btn btn-secondary"},"Apply")):null);
    let content=null;
    if(!showResults) content=null;
    else if(loading&&!scan) content=h("p",{role:"status",className:"mi-message"},"Loading checkpoint…");
    else if(error) content=h("div",{role:"alert",className:"alert alert-danger"},error);
    else if(!scan) content=h("p",{className:"mi-message"},"No results yet. Run the selected integrity-check task in Stash.");
    else {
      const indexedUnknown=!(scan.index_coverage??scan.index_complete);
      const resultScope=scan.index_mode??"full";
      const summary=h("div",{className:"mi-summary"},
        filterTile("Files recorded",num(scan.files),"all"),tile("Bytes recorded",bytes(scan.size_bytes)),
        filterTile("Needs review",num(scan.pending_review??scan.flagged),"review",(scan.pending_review??scan.flagged)?"mi-warn-tile":""),
        filterTile("Reviewed",num(scan.reviewed),"reviewed"),filterTile("All flagged",num(scan.flagged),"flagged"),filterTile("Ignored markers",num(scan.counts?.IGNORED_MARKER),"IGNORED_MARKER"),
        filterTile("Torrent placeholders / downloads",num((scan.counts?.TORRENT_EMPTY??0)+(scan.counts?.TORRENT_PARTIAL??0)),"torrent"),
        filterTile(resultScope==="archive"?"Media without Stash file record":"Unindexed media",scan.unindexed_media==null?"Unknown":num(scan.unindexed_media),"unindexed","",indexedUnknown),
        null);
      const heading=h("div",{className:"mi-run mi-results-checkpoint"},
        h("span",{className:"mi-status "+(scan.complete?"mi-good":"mi-neutral")},scan.complete?"Scan complete":"Incomplete — live or interrupted"),
        h("span",null,"Index: "+(resultScope==="none"?"Skipped":scan.index_complete?"Complete":"Incomplete")+" · "+indexNames[resultScope]),
        scan.walk_errors?h("span",{className:"mi-progress-error"},num(scan.walk_errors)+" walk errors"):null,
        h("details",{className:"mi-checkpoint-details"},
          h("summary",null,"Checkpoint details"),
          h("div",{className:"mi-checkpoint-info"},
            h("span",null,"Started: "+new Date(scan.started).toLocaleString()),
            h("span",null,"Skipped: "+num(scan.skipped)),
            h("div",{className:"mi-root"},h("strong",null,"Roots: "),scan.roots.join("; ")),
            scan.inventory_reused||scan.index_reused?h("div",{className:"mi-root"},"Saved "+[scan.inventory_reused?"filesystem inventory":null,scan.index_reused?"Stash index":null].filter(Boolean).join(" and ")+". New files or changed links may be absent."):null,
            live?.scans?.[mode]?.background?h("div",{className:"mi-root"},"Background snapshot: refresh discovery to verify current coverage."):null)));
      const breakdown=h(React.Fragment,null,
        h("div",{className:"mi-filter-caption"},h("small",null,"Result types · select to filter"),
          statuses.length?btn("Clear result types ("+statuses.length+")",clearStatuses):null),
        h("div",{className:"mi-breakdown"},Object.entries(scan.counts).map(([key,count])=>
          h("button",{type:"button",className:"mi-count "+(statuses.includes(key)?"selected":""),key,"aria-pressed":statuses.includes(key),
            title:statuses.includes(key)?"Remove result type filter":"Include this result type",onClick:()=>toggleStatus(key)},
            statusBadge(key),h("strong",null,num(count))))));
      const secondPanel=mode==="full"&&scan.tolerant_counts?h("div",{className:"mi-groups"},
        h("div",{className:"mi-run"},h("strong",null,"Second pass (flagged videos and archives)"),
          btn(submitting?"Submitting…":"Queue second pass",submitSecondPass,submitting||scanRunning||!scan.complete||!scan.tolerant_counts.PENDING)),
        h("p",null,scan.complete?"Checks flagged videos with CPU error recovery and tests ZIP/CBZ members individually without first-pass size or member-count limits. Original findings and manual review status are retained.":"Available after the full scan completes."),
        h("div",{className:"mi-breakdown"},[
          ["priority","Priority review",scan.priority_review],
          ["tolerant_pending","Pending",scan.tolerant_counts.PENDING],
          ["tolerant_complete","Second pass completed",scan.tolerant_counts.COMPLETE],
          ["tolerant_failed","Second pass failed",scan.tolerant_counts.FAILED],
          ["tolerant_inconclusive","Inconclusive",scan.tolerant_counts.INCONCLUSIVE]
        ].map(([value,title,count])=>h("button",{key:value,type:"button",className:"mi-count "+(filter===value?"selected":""),"aria-pressed":filter===value,onClick:()=>toggleScope(value)},title,h("strong",null,num(count))))),
        h("p",{className:"mi-footnote"},"Priority review excludes completed second-pass validations. Failed, inconclusive and pending findings remain. Tolerant video decodes may contain playback defects; archive CRC checks do not decode images. Large archives can take substantial time. Refresh results during or after the task.")):null;
      const groups=data.dvd_groups??[];
      const groupPanel=(groups.length||group)?h("div",{className:"mi-groups"},
        h("details",null,h("summary",null,num(scan.dvd_flagged)+" DVD findings in "+num(groups.length)+(data.dvd_groups_truncated?"+":"")+" VIDEO_TS folders"),
          h("p",null,"Individual VOB segments may produce timestamp or audio errors when read outside DVD navigation. These findings remain flagged."),
          groups.map(g=>h("button",{key:g.key,type:"button",className:"mi-group "+(group===g.key?"selected":""),onClick:()=>{setGroup(g.key);setFilter("dvd");setPage(1);}},h("span",null,g.path),h("strong",null,num(g.pending)+" pending / "+num(g.count)))),
          data.dvd_groups_truncated?h("p",null,"First 100 folders shown; use path search for others."):null),
        group?h("div",{className:"mi-active-group"},h("span",null,"Folder: "+(groups.find(g=>g.key===group)?.path??"Selected DVD folder")),btn("Clear folder",()=>{setGroup("");setPage(1);})):null):null;
      const goPage=n=>{setPage(Math.min(pages,Math.max(1,n)));setJump("");setBulkConfirm(null);};
      const paging=(key)=>h("div",{className:"mi-pagination",key},
        h("span",null,num(data.matching)+" matching files · Page "+num(pageNow)+" of "+num(pages)),
        h("label",null,"Rows ",h("select",{className:"form-control",value:pageSize,disabled:mutating,onChange:e=>{setPageSize(Number(e.target.value));goPage(1);}},
          [25,50,100,250,500].map(n=>h("option",{key:n,value:n},n)))),
        btn("First",()=>goPage(1),pageNow<=1||mutating),
        btn("Previous",()=>goPage(Math.max(1,pageNow-1)),pageNow<=1||mutating),
        h("form",{className:"mi-jump",onSubmit:e=>{e.preventDefault();if(/^\d+$/.test(jump))goPage(Number(jump));}},
          h("input",{className:"form-control",type:"number",min:1,max:pages,value:jump,placeholder:String(pageNow),"aria-label":"Jump to page",disabled:mutating,onChange:e=>setJump(e.target.value)}),
          h("button",{type:"submit",className:"btn btn-secondary",disabled:!/^\d+$/.test(jump)||mutating},"Go")),
        btn("Next",()=>goPage(pageNow+1),pageNow>=pages||mutating),
        btn("Last",()=>goPage(pages),pageNow>=pages||mutating));
      const eligible=data.rows.filter(r=>r.reviewable&&r.key&&r.token);
      const selectedKeys=new Set(selected.map(r=>r.key));
      const allPage=eligible.length>0&&eligible.every(r=>selectedKeys.has(r.key));
      const filterBulk=(filter==="review"||filter==="reviewed")&&!group&&!extraFilters&&scan.run&&data.matching>0&&data.matching<=10000;
      const bulk=(selected.length||filterBulk||bulkConfirm||bulkMessage)?h("div",{className:"mi-bulk"},
        selected.length?h(React.Fragment,null,
          h("strong",null,num(selected.length)+" selected"),
          btn("Clear selection",()=>{setSelected([]);setBulkConfirm(null);},mutating),
          btn("Mark selected reviewed",()=>setBulkConfirm({ack:true,all:false,count:selected.length}),mutating),
          btn("Reopen selected",()=>setBulkConfirm({ack:false,all:false,count:selected.length}),mutating)):null,
        filterBulk?btn((filter==="review"?"Mark":"Reopen")+" all "+num(data.matching)+" matching"+(filter==="review"?" reviewed":""),()=>setBulkConfirm({ack:filter==="review",all:true,count:data.matching,run:scan.run}),mutating):null,
        bulkConfirm?h("div",{className:"mi-bulk-confirm",role:"status"},
          h("span",null,(bulkConfirm.ack?"Mark reviewed":"Reopen")+" "+num(bulkConfirm.count)+" "+(bulkConfirm.all?"matching":"selected")+" findings? No media files or tags will change."),
          btn("Confirm",()=>bulkApply(bulkConfirm.ack,bulkConfirm.all,bulkConfirm),mutating),btn("Cancel",()=>setBulkConfirm(null),mutating)):null,
        bulkMessage?h("span",{role:"status"},bulkMessage):null):null;
      const table=data.rows.length?h("div",{className:"mi-table-wrap"},
        h("table",{className:"table table-striped mi-table"},
          h("thead",null,h("tr",null,h("th",{scope:"col"},h("input",{type:"checkbox",checked:allPage,disabled:!eligible.length||mutating,"aria-label":"Select visible reviewable rows",onChange:e=>selectRows(eligible,e.target.checked)})),sortable("File / path","path","path_desc"),sortable("Size","size","size_asc","descending"),sortable("Result","status","status_desc"),h("th",{scope:"col"},"Detail"),sortable("Stash","stash_id","stash_id_desc"),sortable("Checked","checked","checked_asc","descending"),h("th",{scope:"col"},"Review"))),
          h("tbody",null,data.rows.map(row=>h("tr",{key:row.key??row.path},
            h("td",null,row.reviewable?h("input",{type:"checkbox",checked:selectedKeys.has(row.key),disabled:mutating,"aria-label":"Select finding",onChange:e=>selectRows([row],e.target.checked)}):null),
            h("td",{className:"mi-path"},h("div",null,row.path),h("small",null,row.kind)),
            h("td",{className:"mi-nowrap"},bytes(row.size_bytes)),
            h("td",null,statusBadge(row.status),row.second_pass?h("div",null,secondBadge(row.second_pass.result,row.kind==="archive")):null),
            h("td",{className:"mi-detail"},
              row.detail?h("details",null,h("summary",null,({
                dvd_timestamp:"DVD · saved timestamp diagnostics only",
                dvd_decode:"DVD · decoder diagnostics",
                timestamp:"Saved timestamp diagnostics only",
                decode:"Decoder diagnostics"
              })[row.diagnostic]|| (row.detail.length>100?row.detail.slice(0,100)+"…":row.detail)),
              h("pre",null,row.detail)): "—",
              row.second_pass?h("details",null,h("summary",null,"Second pass · "+secondLabel(row.second_pass.result,row.kind==="archive")),h("pre",null,row.second_pass.detail),row.second_pass.archive?h(ArchiveMemberFindings,{key:row.token,client,row}):null,h("small",null,"Checked: "+new Date(row.second_pass.checked).toLocaleString())):null),
            h("td",null,row.links?.length?row.links.filter(link=>["scene","image","file"].includes(link.kind)&&/^\d+$/.test(String(link.id))).map((link,i)=>
              h("div",{key:i},link.kind==="file"?"Indexed file "+link.id:h(Link,{to:"/"+link.kind+"s/"+link.id},link.kind+" "+link.id)))
              : row.indexed==="yes"?"Indexed":row.indexed==="no"?"Not indexed":"Unknown"),
            h("td",{className:"mi-nowrap"},row.checked?new Date(row.checked).toLocaleString():"—"),
            h("td",{className:"mi-review-action"},row.reviewable?h(React.Fragment,null,
              row.reviewed?h("span",{className:"mi-status mi-neutral"},"Reviewed"):null,
              ["video","image"].includes(row.kind)&&row.key&&row.token?btn("Open media",()=>setViewer({row,mode})):null,
              btn(row.reviewed?"Reopen":"Mark reviewed",()=>toggleReview(row),mutating,{title:row.reviewed?"Return finding to review queue":"Acknowledge this check without changing its result"})): "—")))))) :
        h("p",{className:"mi-message"},filter==="unindexed"&&indexedUnknown?"Index coverage is skipped, incomplete or limited; unindexed findings are not available.":statuses.length?"No matching files for the selected result types and Show scope. Clear a filter or select All checked files.":filter==="review"&&!search?"No unreviewed findings.":"No matching files.");
      content=h(React.Fragment,null,heading,summary,breakdown,secondPanel,scan.run?h(FolderBrowser,{key:mode+":"+scan.run,client,mode,run:scan.run,selected:folder,onSelect:chooseFolder}):null,groupPanel,loading?h("p",{role:"status",className:"mi-message"},"Updating results…"):h(React.Fragment,null,bulk,paging("top"),table,paging("bottom")));
    }
    return h("section",{className:"mi-page"},
      h("div",{className:"mi-page-header"},h("h2",null,"Media Integrity Checker"),
        showResults&&scanRunning?h("div",{className:"mi-tab-live",role:"status"},
          h("span",{className:"mi-status mi-good"},live?.background?.active?"Background check running":"Check running"),
          livePercent!=null?h(React.Fragment,null,h("progress",{max:100,value:livePercent,"aria-label":"Active check progress"}),h("span",null,livePercent.toFixed(1)+"%")):null):null),
      h("nav",{className:"mi-tabs","aria-label":"Integrity views"},
        h("button",{type:"button",className:!showResults?"active":"","aria-pressed":!showResults,onClick:()=>setShowResults(false)},"Scan"),
        h("button",{type:"button",className:showResults?"active":"","aria-pressed":showResults,onClick:()=>setShowResults(true)},"Results")),
      viewer?h(ReviewViewer,{key:viewer.row.key,row:viewer.row,mode:viewer.mode,client,mutating,onClose:()=>setViewer(null),onReview:async()=>{await toggleReview(viewer.row,viewer.mode);setViewer(null);}}):null,
      !showResults?h(React.Fragment,null,launch,
        !currentMode?h("div",{className:"mi-scan-view"},h("label",null,"View progress ",h("select",{className:"form-control",value:progressMode,onChange:e=>setProgressMode(e.target.value)},
          h("option",{value:"full"},"Integrity check"),h("option",{value:"quick"},"Readability check")))):null,
        h(ProgressPanel,{snapshot:live,mode:scanMode,error:liveError,onSwitch:setProgressMode,client})):
        h(React.Fragment,null,controls,folder?h("div",{className:"mi-folder-active"},h("strong",null,"Folder: "),h("span",null,folder.path),btn("Clear folder filter",clearFolder)):null,
          actionError?h("div",{role:"alert",className:"mi-progress-error"},actionError):null,
          submitMessage.includes("tolerant second pass")?h("p",{role:"status",className:"mi-footnote"},submitMessage):null,content,
          h("p",{className:"mi-footnote"},"Review acknowledgements do not repair or alter files. Decoder errors require manual review.")));

  }
  api.register.route(route,Results);
  api.patch.before("MainNavBar.UtilityItems",props=>[{children:h(React.Fragment,null,props.children,
    h(NavLink,{className:"nav-utility mi-nav",to:route,title:"Start checks and review integrity results","aria-label":"Start checks and review integrity results"},
      h("span",{className:"btn minimal d-flex align-items-center h-100"},"Integrity")))}]);
  api.patch.before("SettingsToolsSection",props=>[{children:h(React.Fragment,null,props.children,
    h("div",{className:"mi-settings-link"},h(Link,{to:route,className:"btn btn-secondary"},"Open Media Integrity Checker (configure and start checks)")))}]);
})();
