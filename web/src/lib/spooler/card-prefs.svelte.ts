// Printer card preferences kept on this device.
export type TimeView = 'eta' | 'elapsed' | 'left';

const TIME_VIEW_KEY = 'spooler.printerTimeView';

function storedTimeView(): TimeView {
	try {
		const v = localStorage.getItem(TIME_VIEW_KEY);
		return v === 'elapsed' || v === 'left' ? v : 'eta';
	} catch {
		return 'eta';
	}
}

class CardPrefs {
	timeView = $state<TimeView>(typeof localStorage !== 'undefined' ? storedTimeView() : 'eta');

	setTimeView(v: TimeView) {
		this.timeView = v;
		try {
			localStorage.setItem(TIME_VIEW_KEY, v);
		} catch {
			/* private mode: it still applies until reload */
		}
	}
}

export const cardPrefs = new CardPrefs();
