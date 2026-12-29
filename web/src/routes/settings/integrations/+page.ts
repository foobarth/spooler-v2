import { redirect } from '@sveltejs/kit';

// Services and data was split into MQTT, Spoolman, Slicer & print requests and
// Camera & monitoring; keep old links working.
export const load = () => {
	redirect(307, '/settings/mqtt');
};
