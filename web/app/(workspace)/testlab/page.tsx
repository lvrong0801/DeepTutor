import { redirect } from "next/navigation";

/** /testlab 沿用原平台的入口习惯：进项目列表。 */
export default function TestlabIndexPage() {
  redirect("/testlab/projects");
}
