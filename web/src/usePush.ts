import { useCallback, useEffect, useState } from 'react';
import type { Api } from './api/client';
import { currentDevice, type DeviceInfo } from './lib/install';
import { browserPlatform, checkState, turnOff, turnOn, type PushPlatform, type PushState, type Result } from './push';

/** For tests: the browser and the phone. */
export interface PushSetup {
  platform?: PushPlatform;
  device?: DeviceInfo;
}

export interface PushControl {
  state: PushState;
  /** A tap is being handled. */
  busy: boolean;
  problem: string | null;
  enable: () => void;
  disable: () => void;
}

/** This phone's notification state and the two taps that change it. Checking the state also saves
 *  the phone's current address with the server, which is what mends a subscription the browser
 *  replaced. So call this where it runs each time the app opens, not only when a menu does. It checks
 *  once, so it waits until the server is `reachable`: a check that failed would mend nothing. */
export function usePush(api: Api, setup: PushSetup = {}, reachable = true): PushControl {
  const [platform] = useState(() => setup.platform ?? browserPlatform());
  const [device] = useState(() => setup.device ?? currentDevice());
  const [state, setState] = useState<PushState>('checking');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (!reachable) return;
    let current = true;
    void checkState(api, platform, device).then((next) => {
      if (current) setState(next);
    });
    return () => {
      current = false;
    };
  }, [api, platform, device, reachable]);

  const run = useCallback((action: (api: Api, platform: PushPlatform) => Promise<Result>) => {
    setBusy(true);
    setProblem(null);
    // `action` is called here, inside the tap, so a permission prompt still counts as asked by it.
    void action(api, platform).then((result) => {
      setState(result.state);
      setProblem(result.problem);
      setBusy(false);
    });
  }, [api, platform]);

  const enable = useCallback(() => run(turnOn), [run]);
  const disable = useCallback(() => run(turnOff), [run]);
  return { state, busy, problem, enable, disable };
}
