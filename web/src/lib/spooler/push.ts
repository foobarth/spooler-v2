// Browser push (VAPID). The service worker is /sw.js (web/static/sw.js),
// registered by the layout; register it here too if that hasn't happened yet.

function b64ToBytes(b64: string) {
	const pad = '='.repeat((4 - (b64.length % 4)) % 4);
	const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
	return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

export async function registration() {
	if (!('serviceWorker' in navigator)) return null;
	return (await navigator.serviceWorker.getRegistration('/')) ?? (await navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null));
}

/** SHA-256 prefix of this browser's push endpoint, matching me.device_id(). */
export async function currentDeviceId(): Promise<string | null> {
	try {
		if (!crypto?.subtle || !navigator.serviceWorker) return null;
		const sub = await (await navigator.serviceWorker.getRegistration())?.pushManager?.getSubscription();
		if (!sub) return null;
		const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(sub.endpoint));
		return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
	} catch {
		return null;
	}
}

export type PushSubscribeResult = { subscription: PushSubscription | null; error: string };

export async function subscribePush(): Promise<PushSubscribeResult> {
	if (!('PushManager' in window)) return { subscription: null, error: 'This browser does not support push notifications.' };
	try {
		const reg = await registration();
		if (!reg) return { subscription: null, error: 'Could not register the service worker.' };
		await navigator.serviceWorker.ready;
		const k = await fetch('/api/push-public-key');
		if (!k.ok) return { subscription: null, error: 'Could not get the push public key.' };
		const { publicKey } = await k.json();
		const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(publicKey) });
		const r = await fetch('/api/push-subscribe', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sub.toJSON()) });
		if (!r.ok) {
			const d = await r.json().catch(() => ({}));
			return { subscription: null, error: d?.error || 'Could not register push subscription.' };
		}
		return { subscription: sub, error: '' };
	} catch (e) {
		return { subscription: null, error: e instanceof Error ? e.message : 'Could not register push subscription.' };
	}
}

export async function unsubscribePush() {
	try {
		const reg = await navigator.serviceWorker?.getRegistration('/');
		const sub = await reg?.pushManager.getSubscription();
		if (!sub) return;
		await fetch('/api/push-unsubscribe', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ endpoint: sub.endpoint }) });
		await sub.unsubscribe();
	} catch {
		/* nothing to undo */
	}
}
