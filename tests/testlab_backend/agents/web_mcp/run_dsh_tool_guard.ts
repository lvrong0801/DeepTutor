// This file is an import smoke diagnostic, not the white-list acceptance runner.
// Run the acceptance spec with the real Host preload registered before the graph.
async function main() {
  await import('../../../../deeptutor/testlab_backend/agents/web_mcp/dsh_tool_guard.js')
}

main().catch(error => { console.error(error); process.exitCode = 1 })
