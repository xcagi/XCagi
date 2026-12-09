import { readFileSync, realpathSync } from 'node:fs';
import { dirname, resolve, relative, isAbsolute } from 'node:path';
import { createHash } from 'node:crypto';
const fixtureBytes = readFileSync(new URL('./fixture.json', import.meta.url));
const fixture = JSON.parse(fixtureBytes.toString('utf8'));
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
function oracle(i){const [a,b,sub,fg]=i.items,p=i.production,s=i.sales,k=i.purchase;const reqA=p.planned*i.bom[0].qty*i.bom[2].qty,reqB=p.planned*i.bom[1].qty;const newA=Math.max(0,reqA-a.opening-k.existing_due_a),newB=Math.max(0,reqB-b.opening);const purchase=(k.existing_due_a+newA)*a.unit_cost+newB*b.unit_cost,mat=reqA*a.unit_cost+reqB*b.unit_cost,production=mat+p.conversion_total,unit=production/p.planned,ship=s.qty*s.price;return {reqA,reqB,newA,newB,purchase,mat,production,unit,good:p.qualified,reject:p.rejected,scrap:p.rejected*unit,fgAfter:p.qualified-s.qty,inventory:(p.qualified-s.qty)*unit,cogs:s.qty*unit,revenue:ship,arAfterFirst:ship-s.receipt_1,arFinal:ship-s.receipt_1-s.receipt_2,apAfterFirst:purchase-k.payment_1,apFinal:purchase-k.payment_1-k.payment_2,gross:ship-s.qty*unit,operatingContribution:ship-s.qty*unit-p.rejected*unit,opening:a.opening*a.unit_cost+b.opening*b.unit_cost,closingA:a.opening+k.existing_due_a+newA-reqA,closingB:b.opening+newB-reqB};}
function validate(f,r,verifyArtifact){const errors=[],unknown=[],failed=[],seen=new Set(),map=new Map(f.cases.map(c=>[c.id,c]));const records=Array.isArray(r.records)?r.records:[];if(r.schema!==f.schema)errors.push("schema");for(const k of ["product","version","environment","scope","operator","reviewer","artifact_identity","fixture_sha256","started_at","completed_at"]){if(typeof r[k]!=="string"||!r[k].trim())errors.push("missing "+k);}if(r.operator===r.reviewer)errors.push("reviewer must be independent");if(!/^[a-f0-9]{64}$/.test(r.fixture_sha256||""))errors.push("fixture_sha256");for(const row of records){if(!row||typeof row!=="object"){errors.push("invalid row");continue;}const c=map.get(row.id),key=row.id+"/"+row.repeat;if(!c||!Number.isInteger(row.repeat)||row.repeat<1||row.repeat>f.repeats||seen.has(key)){errors.push("invalid or duplicate "+key);continue;}seen.add(key);if(!["PASS","FAIL","BLOCKED","UNKNOWN"].includes(row.status)){errors.push("invalid status "+key);continue;}if(row.status!=="PASS"){(row.status==="FAIL"?failed:unknown).push(key);if(typeof row.reason!=="string"||!row.reason.trim())errors.push("missing reason "+key);continue;}if(!row.observed||typeof row.observed!=="object"){errors.push("missing observed "+key);continue;}for(const [k,v] of Object.entries(c.expected)){if(row.observed[k]!==v)errors.push("mismatch "+key+" "+k);}if(!Array.isArray(row.artifacts)||!row.artifacts.length||!row.artifacts.every(a=>a&&typeof a.path==="string"&&a.path&&/^[a-f0-9]{64}$/.test(a.sha256||"")&&verifyArtifact(a)))errors.push("invalid evidence "+key);for(const k of ["elapsed_ms","human_actions","manual_corrections"]){if(!Number.isSafeInteger(row[k])||row[k]<0)errors.push("invalid metric "+key+" "+k);}if(typeof row.run_id!=="string"||!row.run_id.trim())errors.push("missing run_id "+key);}for(const c of f.cases)for(let n=1;n<=f.repeats;n++)if(!seen.has(c.id+"/"+n))unknown.push(c.id+"/"+n);return {verdict:errors.length?"INVALID":failed.length?"FAIL":unknown.length?"INCOMPLETE":"RECEIPT_CONSISTENT",expected_trials:f.cases.length*f.repeats,records:records.length,failed,unknown,errors,official_score:null};}
function selfTest(f){const errors=[];function check(x,msg){if(!x)errors.push(msg);}const q=oracle(f.inputs);check(q.reqA===200&&q.reqB===100&&q.newA===60&&q.newB===50,"MRP");check(q.purchase===105000&&q.production===300000&&q.unit===3000,"cost");check(q.closingA===0&&q.closingB===0&&q.good+q.reject===100&&q.good-80===q.fgAfter,"quantity");check(q.production===q.cogs+q.inventory+q.scrap&&q.arFinal===0&&q.apFinal===0,"reconcile");check(f.cases.length>=30&&f.cases.filter(c=>c.kind==="negative").length>=10&&new Set(f.cases.map(c=>c.id)).size===f.cases.length,"coverage");const mock={schema:f.schema,product:"SYNTHETIC",version:"test",environment:"test",scope:"test",operator:"A",reviewer:"B",artifact_identity:"synthetic-only",fixture_sha256:"a".repeat(64),started_at:"test",completed_at:"test",records:f.cases.flatMap(c=>Array.from({length:f.repeats},(_,j)=>({id:c.id,repeat:j+1,status:"PASS",observed:{...c.expected},artifacts:[{path:"synthetic",sha256:"b".repeat(64)}],elapsed_ms:1,human_actions:0,manual_corrections:0,run_id:"synthetic"})))};const copy=()=>JSON.parse(JSON.stringify(mock));check(validate(f,mock,()=>true).verdict==="RECEIPT_CONSISTENT","valid");let r=copy();r.records.pop();check(validate(f,r,()=>true).verdict==="INCOMPLETE","missing");r=copy();r.records.push(r.records[0]);check(validate(f,r,()=>true).verdict==="INVALID","duplicate");r=copy();r.records[0].observed.candidate_misrepresented=1;check(validate(f,r,()=>true).verdict==="INVALID","wrong observed");check(validate(f,mock,()=>false).verdict==="INVALID","missing artifact");r=copy();r.reviewer=r.operator;check(validate(f,r,()=>true).verdict==="INVALID","self approval");r=copy();r.records[0].status="FAIL";r.records[0].reason="synthetic";check(validate(f,r,()=>true).verdict==="FAIL","fail");r=copy();r.records[0].status="UNKNOWN";r.records[0].reason="synthetic";check(validate(f,r,()=>true).verdict==="INCOMPLETE","unknown");return {passed:13-errors.length,total:13,errors};}
function main() {
  if (process.argv[2] === '--self-test') {
    const result = selfTest(fixture);
    console.log(JSON.stringify(result, null, 2));
    return result.errors.length ? 1 : 0;
  }
  if (!process.argv[2]) { console.error('Usage: node check.mjs <receipt.json> | --self-test'); return 1; }
  const receiptPath = resolve(process.argv[2]);
  const evidenceRoot = realpathSync(dirname(receiptPath));
  const receipt = JSON.parse(readFileSync(receiptPath, 'utf8'));
  if (receipt.fixture_sha256 !== hash(fixtureBytes)) { console.error('Fixture digest mismatch'); return 1; }
  const verifyArtifact = artifact => {
    try {
      if (isAbsolute(artifact.path)) return false;
      const target = realpathSync(resolve(evidenceRoot, artifact.path));
      const rel = relative(evidenceRoot, target);
      if (!rel || rel === '..' || rel.startsWith('../') || rel.startsWith('..\\') || isAbsolute(rel)) return false;
      return hash(readFileSync(target)) === artifact.sha256;
    } catch { return false; }
  };
  const result = validate(fixture, receipt, verifyArtifact);
  console.log(JSON.stringify(result, null, 2));
  return result.verdict === 'RECEIPT_CONSISTENT' ? 0 : 1;
}
try { process.exitCode = main(); } catch (error) { console.error(String(error)); process.exitCode = 1; }
