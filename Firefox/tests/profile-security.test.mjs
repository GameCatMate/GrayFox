import test from "node:test";
import assert from "node:assert/strict";

let reads = 0, writes = [], auth;
const write = (...args) => { writes.push(args); return {guid:"folder"}; };
const modules = {
  PlacesUtils:{bookmarks:{insert:write},promiseBookmarksTree:()=>({})},
  SessionStore:{getWindowState:()=>profile().session,setWindowState:write},
  Downloads:{getList:()=>({})},
  OSKeyStore:{canReauth:()=>true,ensureLoggedIn:(...args)=>auth(...args)},
  SearchService:{init(){},defaultEngine:{id:"a"},defaultPrivateEngine:{id:"b"}}
};
globalThis.ChromeUtils = {importESModule:()=>modules};
globalThis.PathUtils = {join:()=>""};
globalThis.Services = {
  logins:{getAllLogins:()=>{reads++;return [];}},
  prefs:{getChildList:()=>[],getPrefType:k=>k.startsWith("permissions.")?64:128,
         getBoolPref:()=>true,getIntPref:()=>1,setBoolPref:write,setIntPref:write},
};
globalThis.Cc = new Proxy({}, {get:()=>({getService:()=>({})})});
globalThis.Ci = {};
const win = {myBro:{groups:()=>[],write},gBrowser:{selectedBrowser:{}}};
const lib = await import("../chrome/library.sys.mjs");
const tab = {entries:[{url:"https://example.invalid/"}]};
const profile = () => ({format:"mybro-gecko-1",groups:[],session:{windows:[{tabs:[tab]}]}});

test("only fresh successful reauthentication permits password reads",async()=>{
  for (const result of [{authenticated:false},{authenticated:true},{authenticated:true,auth_details:"success_no_password"}]) {
    auth=()=>result;
    await assert.rejects(lib.exportProfile(win));
  }
  assert.equal(reads,0);
  modules.OSKeyStore.isUIBusy=true;
  auth=()=>({authenticated:true,auth_details:"success"});
  await assert.rejects(lib.exportProfile(win));
  modules.OSKeyStore.isUIBusy=false;
  assert.equal(reads,0);
  modules.PlacesUtils.promiseDBConnection=()=>({executeCached:()=>[]});
  globalThis.IOUtils={exists:()=>false};
  auth=message=>({authenticated:!!message,auth_details:"success"});
  const data=await lib.exportProfile(win);
  assert.equal(reads,1);
  assert.equal(Object.keys(data.nativePreferences).some(k=>/^(permissions|dom.security|signon)\./.test(k)),false);
  auth=()=>{throw Error("cancel");};
  await assert.rejects(lib.exportProfile(win));
  assert.equal(reads,1);
});

test("old archives cannot set device, password or transport policy",async()=>{
  writes=[];
  await lib.importProfile({...profile(),nativePreferences:{"permissions.default.camera":1,
    "permissions.default.microphone":1,"dom.security.https_only_mode":false,
    "signon.autofillForms":true,"accessibility.browsewithcaret":true}},win);
  assert.deepEqual(writes.filter(([key])=>typeof key==="string"&&key.includes(".")),[["accessibility.browsewithcaret",true]]);
  writes=[];
  await lib.importProfile({browser:{groups:[],tabs:[]},preferences:{"password-autofill":true}},win);
  assert.equal(writes.some(([key])=>key==="signon.autofillForms"),false);
});

test("aggregate limits reject native and legacy input before any writes",async()=>{
  const large=profile();
  large.session.windows[0].tabs=Array(40).fill({entries:Array(1000).fill(tab.entries[0])});
  let node={};
  for(let n=0;n<70;n++)node={type:2,children:[node]};
  for(const data of [large,{...profile(),bookmarks:node},
    {...profile(),history:Array(190000).fill({}),passwords:Array(11000).fill({})},
    {...profile(),preferences:{extra:"x".repeat(1024*1024+1)}},
    {browser:{tabs:[],groups:[],bookmarks:[node]}},
    {browser:{tabs:[],groups:[],bookmarkFolders:[{id:"a",parentID:"a"}]}},
    {...profile(),bookmarks:{children:Array(60000).fill({})}}]){
    writes=[];
    await assert.rejects(lib.importProfile(data,win));
    assert.deepEqual(writes,[]);
  }
});

test("a closed browser window cannot start applying an archive",async()=>{
  writes=[];
  await assert.rejects(lib.importProfile(profile(),{...win,closed:true}),/прерван/);
  assert.deepEqual(writes,[]);
});

test("legacy download history never registers a live download or retains a path",async()=>{
  const live=[];
  modules.Downloads.getList=()=>({add:d=>live.push(d)});
  modules.Downloads.createDownload=d=>({...d,refresh(){}});
  let saved=[];
  globalThis.IOUtils={exists:()=>saved.length>0,readJSON:()=>saved,writeJSON:(_,rows)=>{saved=rows;}};
  const downloads=[{complete:{}},{failed:{}}].map((state,i)=>({state,startedAt:i,
    destination:"file:///fixture/hidden.txt",sourceURL:"https://example.invalid/item.txt?private"}));
  const result=await lib.importProfile({browser:{groups:[],tabs:[]},downloads},win);
  assert.deepEqual(live,[]);
  assert.equal(result.downloads,2);
  const rows=await lib.importedDownloads();
  assert.equal(rows.length,2);
  assert.equal(rows[0].url,"https://example.invalid/item.txt");
  assert.doesNotMatch(JSON.stringify(saved),/fixture|hidden|private/);
  await lib.clearImportedDownloads();
  assert.deepEqual(await lib.importedDownloads(),[]);
});
