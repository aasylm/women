for (const el of document.querySelectorAll('.trend')) {
  const values=JSON.parse(el.dataset.series); if(!window.Chart){el.replaceWith(document.createTextNode('График недоступен; значения приведены в таблице.'));continue;}
  const years=[...new Set(values.map(v=>v.year))].sort((a,b)=>a-b);
  const series=[['actual','Факт','#087f83',[]],['official','Официальная цель','#a66a0b',[5,4]],['project','Проектная цель','#5265aa',[2,3]]];
  new Chart(el,{type:'line',data:{labels:years,datasets:series.map(([kind,label,color,dash])=>({label,borderColor:color,borderDash:dash,spanGaps:false,data:years.map(y=>{const v=[...new Set(values.filter(v=>v.kind===kind&&v.year===y&&v.value!==null).map(v=>v.value))];return v.length===1?v[0]:null;})}))},options:{responsive:true,plugins:{legend:{labels:{boxWidth:10,font:{size:10}}}}}});
}
