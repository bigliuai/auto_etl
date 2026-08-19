// Route: / — file picker + activity feed + stat chips (§2.1)

import { useCallback, useEffect, useState } from 'react';
import { ActivityFeed } from '../components/inbox/ActivityFeed';
import { FilePicker } from '../components/inbox/FilePicker';
import { HeaderStrip } from '../components/inbox/HeaderStrip';
import { inbox } from '../lib/api';
import { useStore } from '../store';

export default function Inbox() {
  const loadFeed = useStore((s) => s.loadFeed);
  const [fileCount, setFileCount] = useState(0);

  const refresh = useCallback(async () => {
    await Promise.all([
      loadFeed(),
      inbox.files(200).then((files) => setFileCount(files.length)),
    ]);
  }, [loadFeed]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <div className="shell">
      <HeaderStrip fileCount={fileCount} />
      <main className="inbox">
        <FilePicker onAdded={() => void refresh()} />
        <ActivityFeed />
      </main>
    </div>
  );
}
