import '@fontsource/hanken-grotesk/400.css';
import '@fontsource/hanken-grotesk/500.css';
import '@fontsource/hanken-grotesk/700.css';
import './nav.css';
import './drawings.css';
{
const sheets=[
 ["E-102","String map, west half","1:500. Every string of INV-01 to INV-09 filled in its inverter's colour, tints alternating by MPPT, labelled with its ID; table tags, string ends and DC homeruns."],
 ["E-103","String map, east half","1:500. The same for INV-10 to INV-18 on MVS-B."],
 ["G-002","Energy yield report","Loss diagram from 14,987 MWh nominal to the 12,390 MWh P50, monthly table and bars, a month-by-hour heat map of export, P50 to P99, 25-year output with degradation."],
 ["C-102","Setting-out plan","1:1000. Four survey control points, the SW corner of all 216 tables in local grid coordinates, and the key points: buildings, stations, tanks, gate, road, inverters."],
 ["C-103","Pile layout plan","All 2,592 piles with IDs at 1:1000, a typical bay at 1:200 with pile IDs and spacings, piles per inverter block and the two pile types."],
 ["E-002","MV station layout","One 8 x 4 m skid at 1:25: RMU, 3,150 kVA transformer and LV board in plan and elevation, cable entries, clearances; foundation and earth ring at 1:100."],
 ["E-003","Typical DC schematic","INV-01 in full: 24 strings of 26 modules into 12 MPPTs, DC switches, SPDs, insulation monitoring, the LV cable to its MCCB, the earthing and bonding chain, string values from the model."],
 ["E-401","Cable schedule","All 432 DC string cables with run lengths, 18 LV and 3 MV circuits with currents and voltage drop, earthing conductors and totals by cable type."],
 ["E-501","Labelling plan","15 labels and signs drawn as artwork, where each one goes on a key plan, and a schedule with text, quantity, material and standard: 2,158 in all."],
 ["S-102","Mounting table details","Front elevation of one table at 1:100, section through a frame at 1:20, and three 1:5 details: module clamps, rafter to post, post at ground level."],
 ["C-101","General arrangement","Whole plant at 1:1000: boundary, fence, roads, drainage, 216 tables in 18 inverter blocks, MV stations, control building, 20 kV line. Detail A at 1:250."],
 ["E-001","Single line diagram","20 kV tap to POC with metering, POC relay, protection CTs and earthing switches; two 3,150 kVA skids, 18 inverters with LV cable sizes and lengths."],
 ["E-101","Cable routing and earthing","LV and MV trenches routed by the model (MV on the road side, so no LV leg crosses it), earth rings, LV cable table, trench sections at 1:20."],
 ["E-201","Schedules and checks","Inverter and MV cable schedules, BOM, all 27 design rule checks with values and limits, and the energy model basis."],
 ["E-202","DC string connection diagram","All 18 inverters: each MPPT input with its two strings, the table they sit on and the cable run length."],
 ["S-101","Mounting structure","Section S1 at 1:50 with the 21 December shading ray, one table in plan at 1:100 with the cut line, row-spacing calculation."],
 ["G-001","Cover, index and design basis","Project data, drawing index, the discipline checklist, monthly energy chart, key plan at 1:2000."]
];
const disc=[
 ["Site and survey","Topo survey, cadastre, geotech report, hydrology and flood study, access","Assumed; setting-out grid on C-102","Field work; import scripted"],
 ["Layout and stringing","Array layout, setbacks, row pitch, roads, inverter blocks, string map","C-101, E-102, E-103, S-101","Scripted"],
 ["Energy yield","Hourly simulation, loss tree, P50 and P90, clipping","G-002, G-001","Scripted (pvlib)"],
 ["DC electrical","String sizing, fusing check, DC cables, surge protection, isolation","E-001, E-003, E-202, E-401","Scripted"],
 ["AC and MV electrical","LV cables, transformers, RMU, MV switchgear, aux supply","E-001, E-002, E-101, E-401","Scripted"],
 ["Grid connection","POC, metering, protection settings, short-circuit and load-flow study","Assumed values","Scripted study; utility approves"],
 ["Earthing and lightning","Earth grid (IEEE 80), bonding, LPS risk (IEC 62305-2)","Concept on E-002, E-003, E-401","Scripted after soil tests"],
 ["Civil","Grading, drainage, roads, fence, trenches, pads","Setting-out C-102, piles C-103, trench sections","Scripted plus engineer"],
 ["Structural","Mounting and piles: Topic 6 loads, Standard 2800 seismic","Concept on S-101, S-102, C-103","Vendor tool plus engineer"],
 ["Buildings and aux","Control building, water tanks, lighting, HVAC","Shown, not designed","Templates"],
 ["SCADA and security","Plant controller, monitoring, telemetry, CCTV","Not included","Templates plus engineer"],
 ["Documents and permits","Calc book, specs, BOM, SATBA, Tavanir and DoE forms, IFC, as-built","Schedules, BOM, cable schedule E-401","AI drafts; engineer signs"],
 ["Commissioning","IEC 62446-1 test plan and sheets, labels, handover","Labels on E-501","Forms scripted; tests on site"]
];
const rev=[
 ["Rev D","Eight sheets added",["G-002 energy yield report: the loss diagram is read out of the same hourly simulation, step by step","C-102 and C-103: setting-out coordinates for every table and an ID for every one of the 2,592 piles, also written to CSV","E-002 MV station, E-003 typical DC schematic, E-401 full cable schedule (also CSV), E-501 labels and signs, S-102 table details","The build now also checks that the pile count and the DC cable schedule match the model"]],
 ["7.5/10","Electrical (round 2)",["LV cables: desert-soil and grouping derating now applied, with the MV feeder counted in the group; every circuit 3x(1x500) Al, Iz 266 A against Ir 260 A","LV MCCB: 400 A frame rated 800 V AC, Icu 50 kA, Ir 260 A after temperature derating (was 240 A with no margin)","MV cable sized to the 16 kA switchgear rating: 185 mm² instead of 95 mm², with a 35 mm² Cu screen","SLD: separate CT cores and VT windings for M1 and M2, POC relay with CT and VT inputs, protection CTs, core-balance CTs, VT fuses, feeder earthing switches"]],
 ["Yield","Energy model (round 2)",["Row shading and rear gain now come from pvlib infinite-sheds view factors, replacing the flat 1 % and 4 % guesses","Row shading 1.6 % including the 2P-portrait electrical effect; rear gain +7.3 %","MPPT current limit modelled hourly: peak 30.6 A, loss under 0.01 %","P50 12,390 MWh, 1,902 kWh/kWp, PR 82.7 % (77.0 % without the rear side)"]],
 ["7/10","Drawings and code (round 2)",["MV and LV trenches separated, with MV on the road side and 0.30 m clear; MV lengths now measured from the drawn routes","Leaders, masks and dimensions moved clear of the drawing; legends complete; S-101 section cut and north arrow added","Scale text worked out from the viewport scales; skid size and post positions come from the model","Build failures always write BUILD-FAILED.txt; model fingerprint in every title block; silent errors removed"]],
 ["Open","Assumptions to confirm",["Design low of −16 °C leaves only 6.6 V of Voc margin: confirm with IRIMO station data, or drop to 25 modules","Grid fault level, POC location and protection settings come from the distribution company's study","Soil thermal resistivity, albedo, soiling and the 400/500 mm² cable ratings need tests or maker data","Pile embedment, Topic 6 wind and Standard 2800 seismic values for Yazd still to confirm"]]
];
new MutationObserver(()=>{for(const c of document.querySelectorAll('.stack td:not([data-l])')){let i=0,p=c;while(p=p.previousElementSibling)i+=p.colSpan;c.dataset.l=c.closest('table').rows[0].cells[i]?.textContent||''}}).observe(document,{childList:true,subtree:true});
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const rail=document.getElementById('rail');
rail.innerHTML=sheets.map(([n,t,d])=>`<div class="card"><button class="sheetbtn" data-src="sheets/full/${n}.webp" aria-label="Open sheet ${n} full size"><img src="sheets/${n}.webp" alt="Sheet ${n}: ${esc(t)}" loading="lazy" width="1600" height="1130"></button><div class="no">KAVIR-5MW-${n} · ${esc(t)}</div><p>${esc(d)}</p><div class="links"><a href="files/KAVIR-5MW-${n}.pdf" target="_blank" rel="noopener">PDF</a></div></div>`).join('');
document.getElementById('disc').innerHTML=disc.map(r=>`<tr>${r.map((c,i)=>`<td${i==2?' class="n"':''}>${esc(c)}</td>`).join('')}</tr>`).join('');
document.getElementById('rev').innerHTML=rev.map(([s,h,l])=>`<div class="rv"><div class="sc">${esc(s)}</div><h3>${esc(h)}</h3><ul>${l.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>`).join('');
const step=d=>{const c=rail.querySelector('.card');rail.scrollBy({left:d*((c?c.offsetWidth:400)+18),behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'})};
document.getElementById('prev').addEventListener('click',()=>step(-1));
document.getElementById('next').addEventListener('click',()=>step(1));
rail.addEventListener('keydown',e=>{if(e.key==='ArrowRight')step(1);if(e.key==='ArrowLeft')step(-1)});
const dlg=document.getElementById('dlg'),big=document.getElementById('big');
document.addEventListener('click',e=>{const b=e.target.closest('.sheetbtn');if(!b)return;big.src=b.dataset.src;big.alt=b.querySelector('img').alt;try{dlg.showModal()}catch(_){dlg.setAttribute('open','')}});
document.getElementById('close').addEventListener('click',()=>dlg.close());
dlg.addEventListener('click',e=>{if(e.target===dlg)dlg.close()});
}
