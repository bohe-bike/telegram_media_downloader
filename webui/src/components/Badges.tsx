import type { DownloadState, OrganizeStatus } from '../api/types'

const downloadLabels: Record<DownloadState, string> = {
  queued: '排队中',
  retrying: '等待重试',
  downloading: '下载中',
  success: '成功',
  failed: '失败',
  skipped: '已跳过',
}

const organizeLabels: Record<OrganizeStatus, string> = {
  planned: '待执行',
  done: '已执行',
  failed: '失败',
  skipped: '跳过',
}

export function DownloadBadge({ status, retryCount }: { status: DownloadState; retryCount?: number }) {
  const label = status === 'retrying' && retryCount ? `等待重试 · ${retryCount} 次` : downloadLabels[status] ?? status
  const cls = status === 'queued' ? 'skipped' : status
  return <span className={`badge badge--${cls}`}><i className="dot" />{label}</span>
}

export function OrganizeBadge({
  status,
  conflict,
  duplicate,
  action,
  author,
  ruleLayout,
}: {
  status: OrganizeStatus
  conflict?: boolean
  duplicate?: boolean
  action?: string
  author?: string
  ruleLayout?: string
}) {
  if (conflict && status === 'planned') {
    return (
      <span className="badge badge--conflict">
        <i className="dot" />
        {duplicate ? '完全重复' : '冲突'}
      </span>
    )
  }
  if (status === 'planned' && ruleLayout === 'skip') {
    return <span className="badge badge--skipped"><i className="dot" />规则跳过</span>
  }
  if (status === 'planned' && action === 'skip' && !author) {
    return <span className="badge badge--skipped"><i className="dot" />未整理</span>
  }
  const label = status === 'skipped' ? '已跳过' : organizeLabels[status] ?? status
  const cls = status === 'skipped' ? 'skipped' : status
  return <span className={`badge badge--${cls}`}><i className="dot" />{label}</span>
}
