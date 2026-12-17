"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {validateScope,classifyPath} = require("./workstream-scope.js");
const cases=[
  [
    "research own files",
    "research/r1",
    [
      "research/jobs/a.py",
      "tests/research/test_a.py",
      "scripts/research/calc.py"
    ],
    [],
    true
  ],
  [
    "research blocks trading",
    "research/r1",
    [
      "research/jobs/a.py",
      "src/bybit_workbench/x.py"
    ],
    [],
    false
  ],
  [
    "research blocks canon",
    "research/r1",
    [
      "docs/RESEARCH_COMPUTE_RULES_RU.md"
    ],
    [],
    false
  ],
  [
    "docs own files",
    "docs/rules",
    [
      "docs/DEVELOPMENT_RELEASE_RULES_RU.md",
      "README.md",
      "AGENTS.md",
      "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt"
    ],
    [],
    true
  ],
  [
    "docs blocks runtime",
    "docs/rules",
    [
      "operations/dashboard/app.py"
    ],
    [],
    false
  ],
  [
    "core own code",
    "core/exit",
    [
      "src/bybit_workbench/universal_exit/engine.py",
      "operations/connectivity/private_runtime.py",
      "tests/test_universal_exit_engine_p5.py",
      ".github/workflows/quality.yml",
      "bybit_workbench.spec"
    ],
    [],
    true
  ],
  [
    "core blocks catalogue",
    "core/exit",
    [
      "operations/dashboard/instrument_research_catalog.json"
    ],
    [],
    false
  ],
  [
    "research catalogue requires registration",
    "research/catalog",
    [
      "research/exporter.py",
      "operations/dashboard/instrument_research_catalog.json"
    ],
    [],
    false
  ],
  [
    "research catalogue approved",
    "research/catalog",
    [
      "research/exporter.py",
      "operations/dashboard/instrument_research_catalog.json"
    ],
    [
      "owner-approved-ledger-registration"
    ],
    true
  ],
  [
    "cross requires owner approval",
    "cross/workstream",
    [
      "docs/DOCUMENTATION_INDEX_RU.md",
      ".github/workflows/workstream-boundary.yml"
    ],
    [],
    false
  ],
  [
    "cross approved",
    "cross/workstream",
    [
      "docs/DOCUMENTATION_INDEX_RU.md",
      ".github/workflows/workstream-boundary.yml"
    ],
    [
      "owner-approved-cross-contour"
    ],
    true
  ],
  [
    "unknown branch name denied",
    "feature/test",
    [
      "research/job.py"
    ],
    [],
    false
  ],
  [
    "unknown path denied",
    "cross/workstream",
    [
      "outside/new.bin"
    ],
    [
      "owner-approved-cross-contour"
    ],
    false
  ],
  [
    "cross approved archive housekeeping",
    "cross/archive-cleanup",
    [
      "archive/legacy_script_folders_pre_2026-09-15/P53_1M_ENTRY_DISPLACEMENT_V1/file.py",
      "P53_1M_ENTRY_DISPLACEMENT_V1/file.py",
      "archive/patch_backups/old.txt",
      "patch_backups/old.txt",
      "archive/research_tools/exact_touch.py",
      "research_tools/exact_touch.py"
    ],
    [
      "owner-approved-cross-contour"
    ],
    true
  ],
  [
    "core blocks archive housekeeping",
    "core/archive-cleanup",
    [
      "archive/patches/old.txt",
      "patches/old.txt"
    ],
    [],
    false
  ],
  [
    "rename across scope denied old and new",
    "research/rename",
    [
      "research/new.py",
      "src/old.py"
    ],
    [],
    false
  ],
  [
    "core blocks research",
    "core/exit",
    [
      "scripts/research/foo.py"
    ],
    [],
    false
  ],
  [
    "owner-approved CORE may carry causal docs",
    "core/dev-env-001-robot",
    ["AGENTS.md", "docs/DEVELOPMENT_RELEASE_RULES_RU.md", "operations/infrastructure/dev_test_runner.py"],
    ["owner-approved-cross-contour"],
    true
  ],
  [
    "CORE docs still require owner approval",
    "core/dev-env-001-robot",
    ["AGENTS.md", "operations/infrastructure/dev_test_runner.py"],
    [],
    false
  ],
  [
    "invalid traversal denied",
    "research/a",
    [
      "research/../src/evil.py"
    ],
    [],
    false
  ],
  [
    "empty change list denied",
    "research/a",
    [],
    [],
    false
  ]
];
for(const [name,ref,paths,labels,expected] of cases){
  test(name,()=>assert.equal(validateScope(ref,paths,labels).ok,expected));
}
test("catalogue is special ledger",()=>assert.equal(classifyPath("operations/dashboard/instrument_research_catalog.json"),"ledger"));
test("archive path is canonical archive scope",()=>assert.equal(classifyPath("archive/legacy/file.py"),"archive"));
test("legacy Pxx root is archive scope",()=>assert.equal(classifyPath("P53_1M_ENTRY_DISPLACEMENT_V1/file.py"),"archive"));
test("legacy patch root is archive scope",()=>assert.equal(classifyPath("patch_backups/old/file.py"),"archive"));
test("legacy root file is archive scope",()=>assert.equal(classifyPath("P47A_README.txt"),"archive"));
test("legacy launcher is archive scope",()=>assert.equal(classifyPath("START_WORKBENCH.cmd"),"archive"));
test("active build spec is core scope",()=>assert.equal(classifyPath("bybit_workbench.spec"),"core"));
test("retired production root is unknown",()=>assert.equal(classifyPath("production/src/x.py"),"unknown"));
test("unknown path fail closed",()=>assert.equal(classifyPath("outside/new.py"),"unknown"));

const maintenancePaths = [
  "operations/maintenance/storage_retention/retention.py",
  "tests/maintenance/storage_retention/test_retention.py",
  "scripts/maintenance/check.py",
  ".github/scripts/maintenance/check.js",
  ".github/workflows/maintenance-storage-retention.yml",
];
test("maintenance owns exactly the five canonical path classes",()=>{
  assert.equal(validateScope("maintenance/storage-capacity-642",maintenancePaths).ok,true);
  for(const path of maintenancePaths) assert.equal(classifyPath(path),"maintenance");
});
for(const path of ["src/bybit_workbench/x.py","docs/SECURITY.md","research/job.py","operations/infrastructure/component_release_host.py","operations/monitoring/a.py","operations/systemd/a.service","operations/sql/a.sql","operations/dashboard/index.html","tests/test_a.py","scripts/a.py",".github/workflows/quality.yml",".github/scripts/workstream-scope.js",".github/workflows/maintenance-a.yaml",".github/workflows/maintenance-a/x.yml","operations/maintenance2/x.py","operations/maintenance/../monitoring/a.py","uv.lock"]){
  test(`maintenance rejects ${path}`,()=>assert.equal(validateScope("maintenance/storage",[path]).ok,false));
}
for(const stream of ["core","docs","research"]){
  test(`${stream} cannot own isolated maintenance files`,()=>assert.equal(validateScope(`${stream}/x`,maintenancePaths).ok,false));
}
test("maintenance rejects rename from protected path",()=>assert.equal(validateScope("maintenance/rename",[maintenancePaths[0],"operations/monitoring/a.py"]).ok,false));
test("maintenance rejects invalid branch spelling",()=>{
  for(const ref of ["maintenance","maintenance/","maintenance/../core","maintenance/a//b","Maintenance/a","maintenanceX/a"]) assert.equal(validateScope(ref,maintenancePaths).ok,false);
});

const {checkPullRequest}=require("./workstream-scope.js");
async function maintenancePR({files,tree,truncated=false,headRef="maintenance/storage",moveHead=false}){
  const head="a".repeat(40), treeSHA="b".repeat(40);
  let reads=0;
  const pr={base:{ref:"main"},head:{ref:headRef,sha:head,repo:{full_name:"owner/repo"}},changed_files:files.length,labels:[]};
  const errors=[],outputs=[];
  const github={rest:{pulls:{get:async()=>({data:{...pr,head:{...pr.head,sha:moveHead&&++reads>1?"c".repeat(40):head}}}),listFiles:()=>{}},git:{getCommit:async({commit_sha})=>{assert.equal(commit_sha,head);return {data:{tree:{sha:treeSHA}}}},getTree:async({tree_sha,recursive})=>{assert.equal(tree_sha,treeSHA);assert.equal(recursive,"1");return {data:{tree,truncated}}}}},paginate:async()=>files};
  await checkPullRequest({github,context:{payload:{pull_request:{number:1,head:{sha:head}}},repo:{owner:"owner",repo:"repo"}},core:{setFailed:x=>errors.push(x),info:()=>{},setOutput:(...args)=>outputs.push(args)}});
  return {errors,outputs};
}
const own=maintenancePaths[0];
const regular={path:own,mode:"100644",type:"blob"};
const added=[{filename:own,status:"added"}];
test("trusted PR check accepts regular maintenance blob",async()=>{
  const r=await maintenancePR({files:added,tree:[regular]});assert.deepEqual(r.errors,[]);assert.deepEqual(r.outputs,[["workstream","maintenance"]]);
});
for(const [name,tree,truncated] of [
  ["symlink",[{...regular,mode:"120000"}],false],
  ["gitlink",[{...regular,mode:"160000",type:"commit"}],false],
  ["missing changed blob",[],false],
  ["truncated tree",[regular],true],
  ["inherited maintenance symlink",[regular,{path:"operations/maintenance/link",mode:"120000",type:"blob"}],false],
]){
  test(`trusted PR check rejects ${name}`,async()=>{
    const r=await maintenancePR({files:added,tree,truncated});assert.ok(r.errors.length);assert.equal(r.outputs.length,0);
  });
}
test("trusted PR check denies rename from core",async()=>{
  const r=await maintenancePR({files:[{filename:own,previous_filename:"operations/monitoring/old.py",status:"renamed"}],tree:[regular]});assert.ok(r.errors.length);
});
test("trusted PR check accepts deletion of regular maintenance file",async()=>{
  const r=await maintenancePR({files:[{filename:own,status:"removed"}],tree:[]});assert.deepEqual(r.errors,[]);
});
test("trusted PR check rejects moved PR head during validation",async()=>{
  const r=await maintenancePR({files:added,tree:[regular],moveHead:true});assert.ok(r.errors.length);
});
