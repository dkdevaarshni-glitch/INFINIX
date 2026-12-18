import { QRCodeSVG } from 'qrcode.react';
import { QrCode } from 'lucide-react';

const CONFIRMED_STATES = new Set(['CONFIRMED', 'PREPARING', 'READY', 'COLLECTED']);

export function TokenQR({ token, status }) {
  const canShowToken = Boolean(token?.token_no && token?.qr && CONFIRMED_STATES.has(status));

  if (!canShowToken) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-6 text-center shadow-soft">
        <QrCode className="mx-auto mb-2 h-8 w-8 text-slate-400" aria-hidden="true" />
        <p className="text-sm font-bold text-slate-800">Pickup token not issued yet</p>
        <p className="mt-1 text-xs text-slate-500">
          Your pickup token and QR code appear once the backend confirms payment.
        </p>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center rounded-2xl border border-indigo-200 bg-gradient-to-b from-violet-50/70 to-white p-6 text-center shadow-soft">
      <span className="text-xs font-bold uppercase tracking-widest text-violet-700">
        Pickup Token
      </span>
      <p className="mt-1 text-5xl font-black tracking-tight text-indigo-950">
        {token.token_no}
      </p>
      <div className="mt-5 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <QRCodeSVG
          value={token.qr}
          size={192}
          level="M"
          includeMargin={false}
          title={`Pickup QR code for token ${token.token_no}`}
        />
      </div>
    </div>
  );
}
