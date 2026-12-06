export function isSelfMaintenanceTask(task) {
  const text = `${task?.title || ''}\n${task?.description || ''}`.toLowerCase();
  return text.includes('self-maintenance') || text.includes('modstore self-maintenance');
}

// Controlled transport frames already have an upstream dispatch order. The
// marker is only protocol classification, not evidence of authorization.
function isControlledTask(task) {
  return /^\[xcmax:[0-9a-f]{32}:[0-9a-f]{32}\]/.test(String(task?.title || ''));
}

export function enqueueByPriority(queue, item) {
  if (isControlledTask(item?.task) || !isSelfMaintenanceTask(item?.task)) {
    queue.push(item);
    return queue;
  }
  // Legacy maintenance ordering is retained only among legacy frames after
  // the last controlled frame. Neither a controlled message nor a legacy one
  // can use free-form business text to jump ahead of a controlled dispatch.
  let legacyStart = queue.length;
  while (legacyStart > 0 && !isControlledTask(queue[legacyStart - 1]?.task)) {
    legacyStart -= 1;
  }
  const firstNonMaintenance = queue.findIndex(
    (queued, index) => index >= legacyStart && !isSelfMaintenanceTask(queued?.task),
  );
  if (firstNonMaintenance === -1) queue.push(item);
  else queue.splice(firstNonMaintenance, 0, item);
  return queue;
}

export function activeTaskId(runningTaskId, queue) {
  const running = String(runningTaskId || '').trim();
  if (running) return running;
  return String(queue?.[0]?.task?.task_id || '').trim();
}
