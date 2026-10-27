"""Only explicitly requested close retries may release a held cross-machine environment."""
import time


def cleanup_requested(call, client, prefix, root, *, close=None, sleep=time.sleep):
    response=call(prefix+'/cleanup',{})
    for item in response.get('tasks',[]):
        closed=False
        for attempt in range(4):
            try:
                if close:
                    close(client,item['environment'])
                else:
                    client.close_completed(item['environment'])
                closed=True
                break
            except Exception:
                if attempt<3:
                    sleep(15)
        confirmed=call(prefix+'/closed',{**item,'window_closed':closed})
        if closed and confirmed.get('accepted') is True:
            import hashlib
            marker=root/'blocked-windows'/(hashlib.sha256(item['environment'].encode()).hexdigest()+'.json')
            marker.unlink(missing_ok=True)
            journal=root/'jobs'/(item['job_id']+'.dpapi')
            if journal.exists():
                from task_queue.pipeline_files import atomic_bytes
                atomic_bytes(root/'completed'/('closed-'+item['job_id']+'.dpapi'),journal.read_bytes())
                journal.unlink()
