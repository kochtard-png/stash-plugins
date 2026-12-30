/* Read-only results view, served by Stash's own plugin API. */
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
  const fmt = new Intl.NumberFormat();
  const labels = {
    DECODE_OK:"Decoded successfully", ARCHIVE_CRC_OK:"Archive CRC passed",
    READ_OK_UNVERIFIED:"Readable, not decoded", ZERO_BYTES:"Empty file",
    UNREADABLE:"Unreadable", PROBE_REVIEW:"Probe error — review",
    DECODE_REVIEW:"Decode error — review", UNSUPPORTED_MEDIA:"Unsupported media",
    DECODE_TIMEOUT:"Decode timeout", CHANGED:"Changed during check",
    STAT_ERROR:"Filesystem error", MISSING:"Missing file", ARCHIVE_REVIEW:"Archive error — review"
  };
  const good = new Set(["DECODE_OK","ARCHIVE_CRC_OK","READ_OK_UNVERIFIED"]);
  const label = value => labels[value] || value;
  const num = value => fmt.format(value ?? 0);
  const bytes = value => value == null ? "—" : value < 1e3 ? value+" B"
    : value < 1e6 ? (value/1e3).toFixed(1)+" KB"
    : value < 1e9 ? (value/1e6).toFixed(1)+" MB"
    : value < 1e12 ? (value/1e9).toFixed(2)+" GB" : (value/1e12).toFixed(2)+" TB";
  const btn = (title, onClick, disabled=false, extra={}) =>
    h("button",{type:"button",className:"btn btn-secondary",onClick,disabled,...extra},title);
  const tile = (title,value,kind="") => h("div",{className:"mi-tile "+kind},
    h("small",null,title),h("strong",null,value));
  function statusBadge(value) {
    return h("span",{className:"mi-status "+(value==="DECODE_OK"||value==="ARCHIVE_CRC_OK"?"mi-good":good.has(value)?"mi-neutral":"mi-review")},label(value));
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
    const [loading,setLoading]=useState(true);
    const [error,setError]=useState("");
    useEffect(()=>{
      let active=true;
      setLoading(true);setError("");setData(null);
      client.mutate({mutation:operation,variables:{args:{action:"review",mode,filter,search,page}},
        fetchPolicy:"no-cache"}).then(result=>{
        if(!active)return;
        const value=result.data?.runPluginOperation;
        if(!value || !Array.isArray(value.rows) || typeof value.matching!=="number")
          throw new Error("Invalid review response");
        setData(value);
      }).catch(err=>{if(active)setError(err.message||"Unable to load results");})
        .finally(()=>{if(active)setLoading(false);});
      return ()=>{active=false;};
    },[client,mode,filter,search,page,refresh]);
    const scan=data?.scan;
    const pageNow=data?.page ?? page;
    const pages=Math.max(1,Math.ceil((data?.matching??0)/(data?.page_size??50)));
    const changeMode=e=>{setMode(e.target.value);setPage(1);setFilter("review");};
    const changeFilter=e=>{setFilter(e.target.value);setPage(1);};
    const applySearch=e=>{e.preventDefault();setSearch(draft.trim());setPage(1);};
    const controls=h("div",{className:"mi-controls"},
      h("label",null,"Scan",h("select",{className:"form-control",value:mode,onChange:changeMode},
        h("option",{value:"full"},"Full integrity check"),h("option",{value:"quick"},"Quick readability check"))),
      h("label",null,"Show",h("select",{className:"form-control",value:filter,onChange:changeFilter},
        h("option",{value:"review"},"Needs review"),h("option",{value:"all"},"All checked files"),
        h("option",{value:"unindexed"},"Unindexed videos / images"),
        Object.keys(labels).map(key=>h("option",{key,value:key},label(key))))),
      h("form",{className:"mi-search",onSubmit:applySearch},
        h("label",null,"Find path",h("input",{className:"form-control",value:draft,maxLength:256,placeholder:"Filename or folder",onChange:e=>setDraft(e.target.value)})),
        h("button",{type:"submit",className:"btn btn-secondary"},"Search"),
        (draft||search)?btn("Clear",()=>{setDraft("");setSearch("");setPage(1);}):null),
      btn(loading?"Loading…":"Refresh results",()=>setRefresh(v=>v+1),loading));
    let content=null;
    if(loading) content=h("p",{role:"status",className:"mi-message"},"Loading checkpoint…");
    else if(error) content=h("div",{role:"alert",className:"alert alert-danger"},error);
    else if(!scan) content=h("p",{className:"mi-message"},"No results yet. Run the selected integrity-check task in Stash.");
    else {
      const indexedUnknown=!scan.index_complete;
      const summary=h("div",{className:"mi-summary"},
        tile("Files recorded",num(scan.files)),tile("Bytes recorded",bytes(scan.size_bytes)),
        tile("Needs review",num(scan.flagged),scan.flagged?"mi-warn-tile":""),
        tile("Unindexed media",scan.unindexed_media==null?"Unknown":num(scan.unindexed_media)),
        tile("Newly checked",num(scan.checked)),tile("Reused",num(scan.reused)));
      const heading=h("div",{className:"mi-run"},
        h("span",{className:"mi-status "+(scan.complete?"mi-good":"mi-neutral")},scan.complete?"Scan complete":"Incomplete — live or interrupted"),
        h("span",null,"Started: "+new Date(scan.started).toLocaleString()),
        h("span",null,"Index cross-check: "+(indexedUnknown?"Not complete":"Complete")),
        h("span",null,"Walk errors: "+num(scan.walk_errors)),
        h("span",null,"Skipped: "+num(scan.skipped)),
        h("div",{className:"mi-root"},h("strong",null,"Roots: "),scan.roots.join("; ")));
      const breakdown=h("div",{className:"mi-breakdown"},Object.entries(scan.counts).map(([key,count])=>
        h("button",{type:"button",className:"mi-count "+(filter===key?"selected":""),key,
          onClick:()=>{setFilter(key);setPage(1);}},statusBadge(key),h("strong",null,num(count)))));
      const paging=h("div",{className:"mi-pagination"},
        h("span",null,num(data.matching)+" matching files · Page "+num(pageNow)+" of "+num(pages)),
        btn("Previous",()=>setPage(Math.max(1,pageNow-1)),pageNow<=1),
        btn("Next",()=>setPage(pageNow+1),pageNow>=pages));
      const table=data.rows.length?h("div",{className:"mi-table-wrap"},
        h("table",{className:"table table-striped mi-table"},
          h("thead",null,h("tr",null,["File / path","Size","Result","Detail","Stash","Checked"].map(title=>h("th",{key:title,scope:"col"},title)))),
          h("tbody",null,data.rows.map(row=>h("tr",{key:row.path},
            h("td",{className:"mi-path"},h("div",null,row.path),h("small",null,row.kind)),
            h("td",{className:"mi-nowrap"},bytes(row.size_bytes)),
            h("td",null,statusBadge(row.status)),
            h("td",{className:"mi-detail"},row.detail||"—"),
            h("td",null,row.links?.length?row.links.filter(link=>["scene","image"].includes(link.kind)&&/^\d+$/.test(String(link.id))).map((link,i)=>
              h("div",{key:i},h(Link,{to:"/"+link.kind+"s/"+link.id},link.kind+" "+link.id)))
              : row.indexed==="yes"?"Indexed":row.indexed==="no"?"Not indexed":"Unknown"),
            h("td",{className:"mi-nowrap"},row.checked?new Date(row.checked).toLocaleString():"—")))))) :
        h("p",{className:"mi-message"},filter==="unindexed"&&indexedUnknown?"Index cross-check is incomplete; unindexed findings are not yet available.":filter==="review"&&!search?"No files currently need review.":"No matching files.");
      content=h(React.Fragment,null,heading,summary,breakdown,paging,table);
    }
    return h("section",{className:"mi-page"},
      h("h2",null,"Media Integrity Checker"),
      controls,content,
      h("p",{className:"mi-footnote"},"Read-only view of the latest checkpoint for each scan mode. Decoder errors need manual review; unindexed files and readable-only checks do not prove corruption. Refresh to see newly recorded files."));
  }
  api.register.route(route,Results);
  api.patch.before("MainNavBar.UtilityItems",props=>[{children:h(React.Fragment,null,props.children,
    h(NavLink,{className:"nav-utility mi-nav",to:route,title:"Media integrity results","aria-label":"Media integrity results"},
      h("span",{className:"btn minimal d-flex align-items-center h-100"},"Integrity")))}]);
  api.patch.before("SettingsToolsSection",props=>[{children:h(React.Fragment,null,props.children,
    h("div",{className:"mi-settings-link"},h(Link,{to:route,className:"btn btn-secondary"},"Media integrity results")))}]);
})();
