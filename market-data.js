const marketArchive='https://raw.githubusercontent.com/srijankarki07/nepse-data/main/data/';
const marketReference='https://raw.githubusercontent.com/binayabaral/nepal-market-data/main/data/';
const marketSectors={
  banking:'Commercial banks','development-bank':'Development banks',finance:'Finance',
  hydropower:'Hydropower',microfinance:'Microfinance','life-insurance':'Life insurance',
  'non-life-insurance':'Non-life insurance','manufacturing-and-processing':'Manufacturing',
  'hotels-and-tourism':'Hotels & tourism',trading:'Trading',investment:'Investment',others:'Others'
};
const marketPercent=(count,total)=>total?count/total*100:null;
const marketDate=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)&&
  Number.isFinite(Date.parse(value))&&new Date(value).toISOString().slice(0,10)===value;
const marketNumber=value=>value==null||String(value).trim()===''||!Number.isFinite(Number(value))?null:Number(value);
const marketPrice=value=>marketNumber(value)>0?Number(value):null;
const marketSum=values=>values.reduce((total,value)=>total+value,0);
const marketCsvCells=line=>(line.includes('"')?line.split(/,(?=(?:[^"]*"[^"]*")*[^"]*$)/):line.split(','))
  .map(cell=>cell.trim().replace(/^"|"$/g,'').replace(/""/g,'"'));
function marketCsv(text){
  const [first,...lines]=text.replace(/^\uFEFF/,'').trim().split(/\r?\n/);
  return {headers:marketCsvCells(first),lines};
}
function marketRows(text,required){
  const {headers,lines}=marketCsv(text);
  if(required.some(key=>!headers.includes(key)))throw Error('Market feed columns missing: '+required.join(', '));
  return lines.map(line=>{
    const cells=marketCsvCells(line);
    if(cells.length!==headers.length)throw Error('Market feed row has the wrong number of cells');
    return Object.fromEntries(headers.map((key,i)=>[key,cells[i]]));
  });
}
function marketClassification(text){
  const classes=new Map();
  for(const row of marketRows(text,['symbol','instrument_type','status'])){
    const symbol=row.symbol.replaceAll('/','-');
    const ordinary=row.instrument_type==='ordinary'&&row.status==='listed';
    if(!row.instrument_type||!row.status||!symbol||classes.has(symbol))throw Error('Invalid security classification');
    classes.set(symbol,ordinary);
  }
  return classes;
}
function marketIndexHistory(text,ownArchive){
  const field=ownArchive?'date':'published_date';
  const changes=ownArchive?'percentChange':'per_change';
  const turnover=ownArchive?'turnover':'traded_amount';
  const entries=new Map();
  for(const row of marketRows(text,[field,'close'])){
    const date=row[field],close=marketPrice(row.close);
    if(!marketDate(date)||close===null||entries.has(date))throw Error('Invalid or duplicate index close');
    entries.set(date,{close,change:marketNumber(row[changes]),turnover:marketNumber(row[turnover])});
  }
  return entries;
}
function marketRegime(point){
  if(!point.symbolCount||point.total50<.8*point.symbolCount||point.total200<.7*point.symbolCount)return null;
  const fast=marketPercent(point.above50,point.total50),slow=marketPercent(point.above200,point.total200);
  if(fast>=60&&slow>=50)return 'Broad strength';
  if(fast<=40&&slow<50)return 'Broad weakness';
  return 'Mixed';
}
function marketMovingAverages(index){
  const averages=new Map(),window=[];
  let ema=null;
  for(const day of [...index.keys()].sort()){
    const {close}=index.get(day);
    window.push(close);
    if(window.length===21)ema=marketSum(window)/21;
    else if(ema!==null)ema+=(close-ema)*2/22;
    if(window.length>50)window.shift();
    averages.set(day,{close,ema,sma:window.length===50?marketSum(window)/50:null});
  }
  return averages;
}
function calculateMarketOverview({closeFiles,daily,indexFiles,reference,sectorFiles,asOf,previousDay}){
  const classes=marketClassification(reference);
  const relativeHistory=marketIndexHistory(indexFiles.recent,true);
  const index=new Map([...marketIndexHistory(indexFiles.history,false),...relativeHistory]);
  const averages=marketMovingAverages(index);
  const allSessions=new Map(),ordinarySessions=new Map();
  for(const csv of closeFiles){
    const {headers,lines}=marketCsv(csv);
    if(headers[0]!=='date'||headers.length<2||new Set(headers).size!==headers.length)throw Error('Invalid wide close file');
    const symbols=headers.slice(1);
    for(const line of lines){
      const [day,...values]=line.split(',');
      if(!marketDate(day)||day>asOf)continue;
      if(values.length!==symbols.length||allSessions.has(day))throw Error('Invalid or duplicate closing session');
      const all=new Map(),ordinary=new Map();
      for(const [i,symbol] of symbols.entries()){
        const close=marketPrice(values[i]);
        if(close===null)continue;
        all.set(symbol,close);
        if(classes.get(symbol.replaceAll('/','-'))===true)ordinary.set(symbol,close);
      }
      if(all.size){
        allSessions.set(day,all);
        ordinarySessions.set(day,ordinary);
      }
    }
  }
  const days=[...allSessions.keys()].sort();
  if(days.at(-1)!==asOf||days.at(-2)!==previousDay||!relativeHistory.has(asOf)){
    throw Error('The daily, wide and index archives have not reached the same session');
  }
  const current=allSessions.get(asOf);
  const dailyCloses=new Map();
  for(const row of marketRows(daily,['date','symbol'])){
    if(row.date!==asOf||dailyCloses.has(row.symbol))throw Error('Invalid or duplicate dated close');
    const close=marketPrice(row.unadjusted_close??row.close);
    if(close!==null)dailyCloses.set(row.symbol,close);
  }
  if(current.size!==dailyCloses.size||[...current].some(([ticker,close])=>dailyCloses.get(ticker)!==close)){
    throw Error('Dated closes disagree with the wide archive');
  }
  const unknown=[...current.keys()].filter(symbol=>!classes.has(symbol.replaceAll('/','-')));
  if(unknown.length>current.size*.05||ordinarySessions.get(asOf).size<current.size*.5){
    throw Error('The listed-security reference does not cover this session');
  }
  const histories=new Map(),points=[];
  for(const [i,day] of days.entries()){
    const quotes=ordinarySessions.get(day),prior=ordinarySessions.get(days[i-1]);
    const point={date:day,symbolCount:quotes.size,advances:0,declines:0,flat:0,
      above50:0,total50:0,above200:0,total200:0,nearHigh:0,nearLow:0,total52:0};
    const cutoff=new Date(Date.parse(day)-364*86400000).toISOString().slice(0,10);
    for(const [symbol,close] of quotes){
      const last=prior?.get(symbol);
      if(last!==undefined)point[close>last?'advances':close<last?'declines':'flat']++;
      if(!histories.has(symbol))histories.set(symbol,[]);
      const history=histories.get(symbol);
      history.push([day,close]);
      if(i<days.length-60)continue;
      for(const n of [50,200]){
        if(history.length<n)continue;
        point['total'+n]++;
        const average=marketSum(history.slice(-n).map(([,price])=>price))/n;
        if(close-average>Math.abs(close)*1e-12)point['above'+n]++;
      }
      if(day===asOf&&history[0][0]<=cutoff){
        const trailing=history.filter(([session])=>session>=cutoff).map(([,price])=>price);
        if(trailing.length>=200){
          point.total52++;
          if(close>=Math.max(...trailing)*.95-1e-8)point.nearHigh++;
          if(close<=Math.min(...trailing)*1.05+1e-8)point.nearLow++;
        }
      }
    }
    if(i>=days.length-60)points.push({...point,...averages.get(day),regime:marketRegime(point)});
  }
  const benchmark=relativeHistory.get(asOf);
  const sectorDates=Object.fromEntries([5,20].map(count=>[count,days.at(-1-count)]));
  const sectors=Object.entries(marketSectors).map(([key,name])=>{
    const history=sectorFiles[key]?marketIndexHistory(sectorFiles[key],true):new Map();
    const latest=history.get(asOf);
    const row={name,change:latest?.change??null,turnover:latest?.turnover??null};
    for(const n of [5,20]){
      const date=sectorDates[n],anchor=history.get(date),base=index.get(date);
      row['relative'+n]=latest&&anchor&&base?(latest.close/anchor.close/(benchmark.close/base.close)-1)*100:null;
      row['return'+n]=latest&&anchor?(latest.close/anchor.close-1)*100:null;
    }
    return row;
  }).sort((a,b)=>(b.relative20??-Infinity)-(a.relative20??-Infinity)||(b.relative5??-Infinity)-(a.relative5??-Infinity)||a.name.localeCompare(b.name));
  return {version:3,date:asOf,previous:previousDay,allCount:current.size,unknownCount:unknown.length,
    index:benchmark,breadth:points.at(-1),points,sectors};
}
async function fetchMarketOverview(read,cutoff){
  const {latest,previous,years}=JSON.parse(await read(marketArchive+'latest.json'));
  if(!marketDate(latest)||!marketDate(previous)||latest<=previous)throw Error('Market session dates unavailable');
  // A pre-close run can safely leave the prior verified snapshot in place.
  if(latest>cutoff)return null;
  const closeYears=Object.keys(years||{}).map(Number).filter(y=>y<=Number(latest.slice(0,4))).sort((a,b)=>a-b).slice(-3);
  const [closeFiles,daily,reference,recent,history,sectors]=await Promise.all([
    Promise.all(closeYears.map(year=>read(marketArchive+'closes/'+year+'.csv'))),
    read(marketArchive+'daily/'+latest.slice(0,4)+'/'+latest+'.csv'),
    read(marketReference+'reference/nepse-symbols.csv'),
    read(marketArchive+'indices/nepse.csv'),
    read(marketReference+'nepse/NEPSE_INDEX.csv'),
    Promise.all(Object.keys(marketSectors).map(async key=>{
      try{return [key,await read(marketArchive+'indices/'+key+'.csv')];}
      catch{return [key,null];}
    }))
  ]);
  return calculateMarketOverview({closeFiles,daily,reference,indexFiles:{recent,history},
    sectorFiles:Object.fromEntries(sectors),asOf:latest,previousDay:previous});
}

if(typeof module==='object'&&module.exports)module.exports={calculateMarketOverview,fetchMarketOverview,marketRegime};
