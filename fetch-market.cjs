const {fetchMarketOverview}=require('./market-data.js');

async function readMarketFeed(url){
  const response=await fetch(url,{signal:AbortSignal.timeout(18000),cache:'no-store'});
  if(!response.ok)throw Error('Market feed returned HTTP '+response.status+' for '+new URL(url).pathname);
  return response.text();
}

fetchMarketOverview(readMarketFeed,process.argv[2]).then(data=>{
  process.stdout.write(JSON.stringify(data));
}).catch(error=>{
  console.error(error.message);
  process.exitCode=1;
});
