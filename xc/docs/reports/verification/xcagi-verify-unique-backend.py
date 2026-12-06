import collections, csv, hashlib, io, json, pathlib, zipfile
import xml.etree.ElementTree as ET
from _pytest.junitxml import mangle_test_address

root = pathlib.Path('/tmp')
commit = '3cd29a78a3c62174c7d7aa766b2c8fd08d54fd0b'
job = 47611336785
metadata = json.loads((root/'initial-full-artifact-map.json').read_text())
files, nodes, all_counts, failures = {}, set(), collections.Counter(), []
shards = []
collections_hash = set()

def write_csv(rows):
    buffer = io.StringIO(newline='')
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue()

for idx, artifact_id, supplied_sha in metadata:
    src = root / f'initial-full-shard-{idx}.zip'
    assert hashlib.sha256(src.read_bytes()).hexdigest() == supplied_sha
    with zipfile.ZipFile(src) as archive:
        assert archive.testzip() is None
        assert archive.read('tested-commit.txt').decode().strip() == commit
        manifest = json.loads(archive.read('collection.json'))
        collections_hash.add(manifest['sha256'])
        assigned = json.loads(archive.read('assigned-nodes.json'))
        assigned_files = archive.read('assigned-files.txt').decode().splitlines()
        assert len(assigned) == len(set(assigned)) == manifest['assigned_tests']
        assert nodes.isdisjoint(assigned) and set(files).isdisjoint(assigned_files)
        nodes.update(assigned)
        assert {x.split('::', 1)[0] for x in assigned} == set(assigned_files)
        addresses = {}
        for identifier in assigned:
            parts = mangle_test_address(identifier)
            key = ('.'.join(parts[:-1]), parts[-1]); assert key not in addresses
            addresses[key] = identifier
        counts = collections.Counter()
        skipped_on_collection = 0
        by_file = {f: collections.Counter() for f in assigned_files}
        for case in ET.fromstring(archive.read('full.xml')).iter('testcase'):
            key = (case.get('classname'), case.get('name'))
            if key not in addresses:
                assert not key[0] and case.find('skipped') is not None and case.find('skipped').get('message') == 'collection skipped', key
                skipped_on_collection += 1
                continue
            identifier = addresses.pop(key)
            state = next((s for s in ('failure', 'error', 'skipped') if case.find(s) is not None), 'passed')
            counts[state] += 1
            by_file[identifier.split('::', 1)[0]][state] += 1
            if state in ('failure','error'):
                failures.append([idx, hashlib.sha256(identifier.encode()).hexdigest(), state])
        assert not addresses, list(addresses)[:1]
        assert sum(counts.values()) == manifest['assigned_tests']
        all_counts.update(counts);files.update(by_file)
        shards.append({'shard':idx,'artifact_id':artifact_id,'official_zip_sha256':supplied_sha,'files':len(assigned_files),'assigned':len(assigned),'case_results':dict(counts),'additional_collection_skips_excluded':skipped_on_collection})
assert (len(nodes),len(files),len(collections_hash)) == (56882,2157,1)
assert all_counts == {'passed':56270,'failure':401,'error':22,'skipped':189}
assert len(failures) == 423
summary = {'repo_id':1484367460,'product_sha':commit,'workflow_run':job,'unique_node_count':len(nodes),'unique_file_count':len(files),'case_results':dict(all_counts),'collection_sha256':collections_hash.pop(),'method':'SHA-256 and CRC for every official ZIP; fixed source; disjoint assigned files and node IDs; exact JUnit testcase-name mapping; duplicate collection-only skips excluded. Failure/error counts refer to tests, not independent bugs.','shards':shards}
output=root/'xcagi-backend-full-3cd29a78-results.zip'
with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as out:
    out.writestr('summary.json', json.dumps(summary,indent=2)+'\n')
    order=['passed','failure','error','skipped']
    out.writestr('per-file.csv',write_csv([['source_test_file']+order]+[[f]+[files[f][k] for k in order] for f in sorted(files)]))
    out.writestr('red-node-hashes.csv',write_csv([['shard','sha256_of_exact_utf8_node_id','junit_outcome']]+sorted(failures)))
print(len(nodes),len(files),dict(all_counts),len(failures),output.stat().st_size,hashlib.sha256(output.read_bytes()).hexdigest())
