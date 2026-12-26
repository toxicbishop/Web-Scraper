export default function StatusBadge({ status }: { status: string }) {
  return <span className={"badge " + status}><span className={"dot " + status} />{status}</span>;
}
