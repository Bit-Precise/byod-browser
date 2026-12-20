import {setTimeout as delay} from 'node:timers/promises';

// CDP can advertise the pending URL while the renderer still has its initial
// empty document. Sending WebUI messages then triggers Chromium's IPC checks.
export async function waitForGrips(call, evaluate) {
  const url = 'grips://exam.cs.ac.cn/';
  for (let i = 0; i < 150; ++i) {
    const {frameTree} = await call('Page.getFrameTree');
    if (frameTree.frame.url === url && !frameTree.frame.unreachableUrl) {
      try {
        if (await evaluate(`location.href === '${url}' &&
            document.readyState === 'complete' &&
            document.querySelector('#exam-app')?.src === 'https://exam.cs.ac.cn/' &&
            typeof window.chrome?.send === 'function'`)) return;
      } catch (error) {
        if (!/context.*destroyed|Cannot find context/i.test(String(error))) throw error;
      }
    }
    await delay(100);
  }
  throw Error('Timed out waiting for the committed Grips exam bridge');
}
