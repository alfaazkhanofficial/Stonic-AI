import { ReactNode } from "react"; import { ArrowLeft } from "lucide-react"; import { go } from "../lib/store";
export function Page({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return <div className="panel page"><div className="pagehead"><button className="back" onClick={() => go("home")}><ArrowLeft size={13} />Back</button><span>{title}</span><span className="sp" />{right}</div><div className="pagebody">{children}</div></div>;
}
export const Toggle = ({ on, set, label }: { on: boolean; set: (v: boolean) => void; label: string }) => <button className={"tog" + (on ? " on" : "")} role="switch" aria-checked={on} aria-label={label} onClick={() => set(!on)} />;
