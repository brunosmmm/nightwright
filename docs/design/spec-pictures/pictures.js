"use strict";
/* Content only: names, places on a grid, connections. No colors, sizes or styles: pictures-draw.js decides the look.
   `at` is [column, row]. A place in the map is fixed, so a part is always found in the same spot. */
const MAP = {
  system: {type:"map", title:"nightwright: the main parts", say:"Click a part to see the work going on there. Agent runs can be opened.",
    nodes:[
      {id:"cli", name:"Command line and terminal app", say:"nw, for you and for agents", at:[1,1]},
      {id:"dash", name:"Dashboard", say:"The web pages", at:[3,1]},
      {id:"specs", name:"Ideas and specs", say:"What to build and why", at:[1,2]},
      {id:"queue", name:"Queue", say:"Decides the next step of every item", at:[2,2]},
      {id:"ask", name:"Questions", say:"To stewards, the conductor and you", at:[3,2]},
      {id:"runs", name:"Agent runs", say:"Start and follow each agent", at:[1,3], open:"runs"},
      {id:"tests", name:"Tests", say:"Run each project's own checks", at:[2,3]},
      {id:"merge", name:"Merging", say:"Test once more, then merge", at:[3,3]},
      {id:"hist", name:"History", say:"Every step and its cost", at:[4,3]},
      {id:"claude", name:"Claude, Cursor or Pi", at:[1,4], out:1},
      {id:"server", name:"Test server", at:[2,4], out:1},
      {id:"repos", name:"Your repositories", at:[3,4], out:1}],
    links:[["cli","specs","writes"],["cli","queue","adds work"],["dash","ask","your answers"],["dash","hist","reads"],["queue","specs","reads"],["queue","ask","asks"],
      ["queue","runs","starts"],["queue","tests","runs"],["queue","merge","finished work"],["queue","hist","records"],["runs","claude","starts"],["tests","server","sends jobs"],["merge","repos","merges to main"]]},
  runs: {type:"map", title:"Inside Agent runs", say:"How one agent is started, followed and kept apart from the others.",
    nodes:[
      {id:"queue", name:"Queue", at:[2,1], out:1},
      {id:"prompt", name:"Prompt builder", say:"Role, spec and earlier findings", mod:"personas.py", at:[1,2]},
      {id:"runner", name:"Launcher", say:"Picks the agent, its limits and settings", mod:"runner.py", at:[2,2]},
      {id:"remote", name:"Remote runs", say:"Send a run to a server", mod:"remote_personas.py", at:[3,2]},
      {id:"sess", name:"Sessions", say:"Continue an earlier conversation", mod:"sessions.py", at:[1,3]},
      {id:"wrap", name:"Run wrapper", say:"Keeps the agent alive when nw restarts", mod:"runproc.py", at:[2,3]},
      {id:"server", name:"Worker server", at:[3,3], out:1},
      {id:"tmp", name:"Private /tmp", say:"Own scratch folder for each run", mod:"private_tmp.py", at:[1,4]},
      {id:"claude", name:"Claude, Cursor or Pi", at:[2,4], out:1},
      {id:"folder", name:"Run folder", say:"Prompt, output, result", at:[3,4], store:1}],
    links:[["queue","prompt","asks for a prompt"],["queue","runner","starts a run"],["prompt","sess","new or continued"],["runner","remote","or"],["remote","server","sends"],
      ["runner","wrap","starts"],["wrap","tmp","sets up"],["wrap","claude","runs"],["wrap","folder","writes"]]},
  data: {type:"data", title:"nightwright: what is stored", say:"Plain files, no database. Each box is one kind of record.",
    nodes:[
      {id:"idea", name:"Idea", where:"ideas file (org)", f:["title and summary","project, epic","open questions, log"], at:[1,1]},
      {id:"spec", name:"Spec", where:"docs/specs, in the project", f:["design","acceptance criteria","status"], at:[2,1]},
      {id:"camp", name:"Queue item", where:"campaign folder", f:["state and priority","branch","cost so far"], at:[3,1]},
      {id:"ask", name:"Question", where:"escalations folder", f:["options","answer, and who gave it"], at:[1,2]},
      {id:"run", name:"Agent run", where:"in the item's folder", f:["role, model","verdict","cost"], at:[2,2]},
      {id:"step", name:"Step", where:"the item's ledger", f:["what happened","when, and by whom"], at:[3,2]},
      {id:"test", name:"Test result", where:"in the item's folder", f:["command","passed or failed"], at:[4,2]},
      {id:"event", name:"Event", where:"one stream for all items", f:["what a person or agent should notice"], at:[3,3]}],
    links:[["idea","spec","becomes"],["spec","camp","is built by"],["camp","ask","may ask many"],["camp","run","has many"],["camp","step","has many"],["camp","test","has many"],["step","event","some become"]]}
};
/* what one idea or spec shows: at most two pictures; `on` is the map it is drawn on */
const PICS = {
  "IDEA-1732": {part:["runs"], pics:[{type:"change", title:"Each agent now gets its own /tmp, removed with the run", on:"runs", built:1,
    marks:{tmp:["new","Puts the run's own folder in place of /tmp"], wrap:["changed","Starts the agent inside it, or without it if that fails"]}}]},
  "IDEA-1860": {part:["queue"], pics:[{type:"order", title:"The spec writer keeps working while nw restarts", built:1,
    actors:["nw, before","Spec writer","nw, after"],
    steps:[[0,1,"starts it"],["note",0,"new code arrives"],["end",0,"stops at once; it used to wait 8 to 15 minutes"],["start",2,"starts with the new code"],[2,1,"finds it still running"],["note",1,"keeps writing"],[1,2,"finished spec"],["note",2,"checks and commits it"]]}]},
  "IDEA-1840": {part:["queue"], pics:[]},
  "IDEA-1736": {part:["dash"], pics:[{type:"change", title:"The Ideas page reads what the dashboard already keeps", sketch:1,
    base:{nodes:[
      {id:"home", name:"Home page", at:[1,1]},{id:"road", name:"Roadmap page", at:[2,1]},{id:"page", name:"Ideas page", at:[3,1]},
      {id:"srv", name:"Dashboard server", mod:"dashboard/server.py", at:[2,2]},
      {id:"snap", name:"Queue overview", mod:"dashboard/snapshot.py", at:[1,3]},{id:"rdata", name:"Roadmap data", mod:"dashboard/roadmap.py", at:[2,3]},{id:"idata", name:"Ideas data", mod:"dashboard/ideas.py", at:[3,3]},
      {id:"org", name:"Ideas file", at:[3,4], store:1}],
      links:[["home","srv",""],["road","srv",""],["page","srv","asks for ideas"],["srv","snap",""],["srv","rdata",""],["srv","idata",""],["idata","org","reads"]]},
    marks:{page:["new","List, search and read ideas"]}},
    {type:"screen", title:"The approved Ideas page", src:"SCREEN"}]}
};
/* work going on now, by part of the system */
const WORK = {queue:["IDEA-1862","IDEA-1858","IDEA-1853","IDEA-1860"], ask:["IDEA-1845","IDEA-1844"], runs:["IDEA-1870","IDEA-1871"], dash:["IDEA-1795","IDEA-1799","IDEA-1792","IDEA-1868","IDEA-1736","IDEA-1737"]};
