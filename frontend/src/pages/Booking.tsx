import React, { useState } from 'react';
import { PageContainer } from '@/components/common/PageContainer';
import { Card } from '@/components/common/Card';
import { Button } from '@/components/common/Button';
import { Input } from '@/components/common/Input';
import { Loader } from '@/components/common/Loader';
import { StatusBadge } from '@/components/common/StatusBadge';
import { useBooking } from '@/hooks/useBooking';
import { STATUS } from '@/utils/status';
import { useExecutionEvents } from '@/hooks/useExecutionEvents';
import { WorkflowTimeline } from '@/components/booking/WorkflowTimeline';
import { ResultCard } from '@/components/booking/ResultCard';
import { ErrorCard } from '@/components/booking/ErrorCard';
import { QRPaymentModal } from '@/components/booking/QRPaymentModal';
import { bookingService } from '@/services/bookingService';

export const Booking: React.FC = () => {
  const { submitBooking, reset, isSubmitting, status, result, errors, requestId } = useBooking();
  const { events, isSubscribed, error: eventError } = useExecutionEvents(requestId);

  const [formData, setFormData] = useState({
    movie: '',
    city: '',
    show_date: '',
    preferred_theatre: '',
    preferred_time: '',
    seat_preference: '',
    ticket_count: 1,
  });

  const [aiPrompt, setAiPrompt] = useState('');
  const [isParsing, setIsParsing] = useState(false);
  const [aiFeedback, setAiFeedback] = useState<string | null>(null);

  const handleAiParse = async () => {
    if (!aiPrompt.trim()) return;
    setIsParsing(true);
    setAiFeedback(null);
    try {
      const res = await bookingService.parsePrompt(aiPrompt);
      const input = res.booking_input;
      setFormData({
        movie: input.movie || '',
        city: input.city || '',
        show_date: input.show_date || '',
        preferred_theatre: input.preferred_theatre || '',
        preferred_time: input.preferred_time || '',
        seat_preference: input.seat_preference || '',
        ticket_count: input.ticket_count || 1,
      });
      setAiFeedback(`✨ Extracted with ${(res.confidence * 100).toFixed(0)}% confidence! Review and confirm below.`);
    } catch (err: any) {
      const msg = err?.response?.data?.detail || err?.message || 'Failed to parse prompt with AI';
      setAiFeedback(`⚠️ ${msg}`);
    } finally {
      setIsParsing(false);
    }
  };

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const { name, value } = e.target;
    setFormData(prev => ({
      ...prev,
      [name]: name === 'ticket_count' ? parseInt(value) || 1 : value
    }));
  };

  // Required validation
  const isValid = 
    formData.movie.trim() !== '' && 
    formData.city.trim() !== '' && 
    formData.show_date.trim() !== '' && 
    formData.ticket_count >= 1 && 
    formData.ticket_count <= 10;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!isValid) return;

    submitBooking({
      movie: formData.movie,
      city: formData.city,
      show_date: formData.show_date,
      preferred_theatre: formData.preferred_theatre || undefined,
      preferred_time: formData.preferred_time || undefined,
      seat_preference: formData.seat_preference || undefined,
      ticket_count: formData.ticket_count,
    });
  };

  // Enforce state precedence: if any workflow.failed event exists, force FAILED status immediately
  let derivedStatus = status;
  if (events.some(e => e.event_type === 'WORKFLOW_FAILED' || e.step.includes('workflow.failed'))) {
    derivedStatus = STATUS.FAILED;
  }

  const isWorking = isSubmitting || derivedStatus === STATUS.QUEUED || derivedStatus === STATUS.RUNNING;
  const showForm = derivedStatus === null;

  // Derive QR props from events
  const qrEvent = events.find(e => e.event_type === 'PAYMENT_QR_READY');
  const qrImage = qrEvent?.payload?.qr_image || null;
  const amount = qrEvent?.payload?.amount || null;
  const expiresIn = qrEvent?.payload?.expires_in || null;
  const isQROpen = !!qrEvent;

  // Determine payment status from events
  let paymentStatus: 'pending' | 'success' | 'failed' | 'timeout' | 'cancelled' | null = null;
  if (isQROpen) {
    const paymentEvents = events.filter(e => e.payload && e.payload.payment_status);
    if (paymentEvents.length > 0) {
      const lastPaymentStatus = paymentEvents[paymentEvents.length - 1].payload.payment_status;
      if (lastPaymentStatus === 'SUCCESS') paymentStatus = 'success';
      else if (lastPaymentStatus === 'FAILED') paymentStatus = 'failed';
      else if (lastPaymentStatus === 'TIMEOUT') paymentStatus = 'timeout';
      else if (lastPaymentStatus === 'CANCELLED') paymentStatus = 'cancelled';
      else if (lastPaymentStatus === 'PENDING') paymentStatus = 'pending';
    }
  }

  return (
    <PageContainer title="BookMyShow Integration">
      
      <QRPaymentModal 
        isOpen={isQROpen}
        qrImage={qrImage}
        amount={amount}
        expiresIn={expiresIn}
        paymentStatus={paymentStatus}
      />

      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--spacing-lg)' }}>
        
        {/* Header with Status */}
        {derivedStatus && (
          <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 'var(--spacing-sm)' }}>
            <span style={{ fontWeight: 'bold' }}>Current Status:</span>
            <StatusBadge status={derivedStatus} />
          </div>
        )}

        {/* Input Form (Visible initially) */}
        {showForm && (
          <>
            {/* AI Natural Language Extractor Card */}
            <Card title="⚡ Quick Prompt (AI Auto-Fill)">
              <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--spacing-sm)' }}>
                <p style={{ margin: 0, fontSize: '0.9rem', color: '#666' }}>
                  Describe what you want to book in plain English, and the LLM will extract and populate the booking parameters automatically.
                </p>
                <div style={{ display: 'flex', gap: 'var(--spacing-sm)', alignItems: 'center' }}>
                  <input
                    type="text"
                    style={{
                      flex: 1,
                      padding: '10px 14px',
                      borderRadius: '6px',
                      border: '1px solid #ccc',
                      fontSize: '0.95rem',
                    }}
                    placeholder="e.g. Book 2 tickets for Deadpool & Wolverine in Mumbai tomorrow night at PVR"
                    value={aiPrompt}
                    onChange={(e) => setAiPrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        handleAiParse();
                      }
                    }}
                    disabled={isParsing || isWorking}
                  />
                  <Button
                    type="button"
                    onClick={handleAiParse}
                    disabled={isParsing || !aiPrompt.trim()}
                    style={{ whiteSpace: 'nowrap' }}
                  >
                    {isParsing ? 'Extracting...' : '✨ Auto-Fill with AI'}
                  </Button>
                </div>
                {aiFeedback && (
                  <div style={{
                    padding: '8px 12px',
                    borderRadius: '4px',
                    fontSize: '0.88rem',
                    backgroundColor: aiFeedback.startsWith('✨') ? '#e6f7ff' : '#fff1f0',
                    color: aiFeedback.startsWith('✨') ? '#0050b3' : '#cf1322',
                    border: `1px solid ${aiFeedback.startsWith('✨') ? '#91d5ff' : '#ffa39e'}`,
                  }}>
                    {aiFeedback}
                  </div>
                )}
              </div>
            </Card>

            <Card title="Booking Parameters">
            <form onSubmit={handleSubmit}>
              <fieldset disabled={isWorking} style={{ border: 'none', padding: 0, margin: 0 }}>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0 var(--spacing-md)' }}>
                  <Input 
                    label="Movie Name *" 
                    name="movie" 
                    value={formData.movie} 
                    onChange={handleChange} 
                    placeholder="e.g. Deadpool & Wolverine" 
                    required 
                  />
                  <Input 
                    label="City *" 
                    name="city" 
                    value={formData.city} 
                    onChange={handleChange} 
                    placeholder="e.g. Mumbai" 
                    required 
                  />
                  <Input 
                    label="Show Date *" 
                    name="show_date" 
                    type="date" 
                    value={formData.show_date} 
                    onChange={handleChange} 
                    required 
                  />
                  <Input 
                    label="Tickets *" 
                    name="ticket_count" 
                    type="number" 
                    min="1" 
                    max="10" 
                    value={formData.ticket_count} 
                    onChange={handleChange} 
                    required 
                  />
                  <Input 
                    label="Preferred Theatre (Optional)" 
                    name="preferred_theatre" 
                    value={formData.preferred_theatre} 
                    onChange={handleChange} 
                    placeholder="e.g. PVR Phoenix" 
                  />
                  <Input 
                    label="Preferred Time (Optional)" 
                    name="preferred_time" 
                    value={formData.preferred_time} 
                    onChange={handleChange} 
                    placeholder="e.g. 07:30 PM" 
                  />
                  <Input 
                    label="Seat Preference (Optional)" 
                    name="seat_preference" 
                    value={formData.seat_preference} 
                    onChange={handleChange} 
                    placeholder="e.g. any, rear, middle" 
                  />
                </div>
                
                <div style={{ marginTop: 'var(--spacing-md)' }}>
                  <Button type="submit" disabled={!isValid || isWorking} isLoading={isWorking}>
                    {isWorking ? 'Submitting...' : 'Execute Booking'}
                  </Button>
                </div>
              </fieldset>
            </form>
          </Card>
        </>
      )}

        {/* Loading Experience & Workflow Timeline */}
        {isWorking && (
          <Card title="Agent Execution">
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', padding: 'var(--spacing-xl) 0' }}>
              <Loader size="lg" text="Agent is executing booking workflow in browser..." />
              
              <div style={{ width: '100%', maxWidth: '400px', marginTop: 'var(--spacing-xl)' }}>
                <WorkflowTimeline status={derivedStatus} events={events} isSubscribed={isSubscribed} error={eventError} />
              </div>
            </div>
          </Card>
        )}

        {/* Success Output */}
        {derivedStatus === STATUS.COMPLETED && result && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--spacing-lg)' }}>
            <ResultCard result={result} />
            
            <Card title="Workflow Review">
              <WorkflowTimeline status={derivedStatus} events={events} isSubscribed={isSubscribed} error={eventError} />
              <div style={{ marginTop: 'var(--spacing-lg)', borderTop: '1px solid var(--color-border)', paddingTop: 'var(--spacing-md)' }}>
                <Button variant="outline" onClick={reset}>Make Another Booking</Button>
              </div>
            </Card>
          </div>
        )}

        {/* Failure Output */}
        {derivedStatus === STATUS.FAILED && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--spacing-lg)' }}>
            <ErrorCard errors={errors} onRetry={reset} />
            <Card>
              <WorkflowTimeline status={derivedStatus} events={events} isSubscribed={isSubscribed} error={eventError} />
            </Card>
          </div>
        )}

      </div>
    </PageContainer>
  );
};
