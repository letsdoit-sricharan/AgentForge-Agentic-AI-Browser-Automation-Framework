import React, { useState, useEffect } from 'react';

interface QRPaymentModalProps {
  isOpen: boolean;
  qrImage: string | null;
  amount: number | null;
  expiresIn: number | null;
  paymentStatus: 'pending' | 'success' | 'failed' | 'timeout' | 'cancelled' | null;
}

export const QRPaymentModal: React.FC<QRPaymentModalProps> = ({
  isOpen, qrImage, amount, expiresIn, paymentStatus
}) => {
  const [timeLeft, setTimeLeft] = useState<number | null>(null);

  useEffect(() => {
    if (isOpen && expiresIn !== null && timeLeft === null) {
      setTimeLeft(expiresIn);
    }
  }, [isOpen, expiresIn, timeLeft]);

  useEffect(() => {
    if (!isOpen || timeLeft === null || timeLeft <= 0 || paymentStatus === 'success' || paymentStatus === 'failed' || paymentStatus === 'timeout' || paymentStatus === 'cancelled') {
      return;
    }

    const timer = setInterval(() => {
      setTimeLeft((prev) => {
        if (prev === null || prev <= 1) {
          clearInterval(timer);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);

    return () => clearInterval(timer);
  }, [isOpen, timeLeft, paymentStatus]);

  if (!isOpen) return null;

  const formatTime = (seconds: number) => {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
  };

  const renderStatus = () => {
    if (paymentStatus === 'success') return <div style={{ color: 'green', fontWeight: 'bold' }}>Payment successful!</div>;
    if (paymentStatus === 'failed') return <div style={{ color: 'red', fontWeight: 'bold' }}>Payment failed.</div>;
    if (paymentStatus === 'timeout') return <div style={{ color: 'red', fontWeight: 'bold' }}>Payment timed out.</div>;
    if (paymentStatus === 'cancelled') return <div style={{ color: 'red', fontWeight: 'bold' }}>Payment cancelled.</div>;
    if (timeLeft === 0) return <div style={{ color: 'red', fontWeight: 'bold' }}>QR Code Expired</div>;
    
    return <div style={{ color: 'orange', fontWeight: 'bold' }}>Waiting for payment confirmation...</div>;
  };

  return (
    <div style={{
      position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
      backgroundColor: 'rgba(0, 0, 0, 0.7)',
      display: 'flex', alignItems: 'center', justifyContent: 'center',
      zIndex: 1000
    }}>
      <div style={{ maxWidth: '400px', width: '100%', background: 'var(--color-surface, #fff)', borderRadius: '8px', padding: '1.5rem', color: 'var(--color-text, #000)' }}>
        <h2 style={{ marginTop: 0, textAlign: 'center' }}>Complete Payment</h2>
        
        {amount && (
          <div style={{ fontSize: '1.5rem', fontWeight: 'bold', textAlign: 'center', marginBottom: '1rem' }}>
            ₹{amount}
          </div>
        )}

        {qrImage ? (
          <div style={{ display: 'flex', justifyContent: 'center', marginBottom: '1rem' }}>
            <img src={qrImage} alt="Payment QR Code" style={{ width: '250px', height: '250px', border: '1px solid #ccc', borderRadius: '8px' }} />
          </div>
        ) : (
          <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', width: '250px', height: '250px', margin: '0 auto 1rem', border: '1px dashed #ccc' }}>
            No QR Image Available
          </div>
        )}

        <div style={{ textAlign: 'center', marginBottom: '1rem', color: 'var(--color-text-secondary, #666)' }}>
          Scan this QR using PhonePe, Google Pay, Paytm, or another UPI app.
        </div>

        {timeLeft !== null && paymentStatus !== 'success' && paymentStatus !== 'failed' && paymentStatus !== 'cancelled' && (
          <div style={{ textAlign: 'center', fontSize: '1.2rem', marginBottom: '1rem' }}>
            Time remaining: <strong>{formatTime(timeLeft)}</strong>
          </div>
        )}

        <div style={{ textAlign: 'center', marginTop: '1.5rem' }}>
          {renderStatus()}
        </div>
      </div>
    </div>
  );
};
