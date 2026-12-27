"""Schedule independent jobs within the available CPU budget."""
from concurrent.futures import ThreadPoolExecutor
import os


def worker_count(jobs, *, limit, threads_per_job=1):
    """Cap workers by the workload and the CPUs available to this process."""
    available = getattr(os, 'process_cpu_count', os.cpu_count)() or 1
    return min(jobs, limit, max(1, available // threads_per_job))


def map_jobs(function, jobs, *, limit, threads_per_job=1):
    """Yield results in input order, bypassing pool setup for a single worker."""
    jobs = list(jobs)
    workers = worker_count(len(jobs), limit=limit, threads_per_job=threads_per_job)
    if workers <= 1:
        yield from map(function, jobs)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        yield from pool.map(function, jobs)
