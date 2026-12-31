import { fireEvent, render, screen } from '@testing-library/react';
import FormConfirmationModal from './FormConfirmationModal';

jest.mock('utils/useTypedIntl', () => ({
  useTypedIntl: () => ({
    messages: {
      signup_modal_title: 'Confirm signup',
      edit_settings_api_key_confirmation_title: 'Confirm changes',
      edit_settings_api_key_confirmation_cancel_btn: 'Cancel',
      edit_settings_api_key_confirmation_confirm_btn: 'Confirm'
    }
  })
}));

describe('FormConfirmationModal', () => {
  const comparisonElement = <div data-testid="comparison-element">Comparison</div>;

  it('renders the signup modal content', () => {
    render(<FormConfirmationModal show onHide={jest.fn()} comparisonElement={comparisonElement} mode="signup" />);

    expect(screen.getByTestId('form-confirmation-modal')).toBeInTheDocument();
    expect(screen.getByTestId('form-confirmation-title')).toHaveTextContent('Confirm signup');
    expect(screen.getByTestId('comparison-element')).toBeInTheDocument();
    expect(screen.getByTestId('form-confirmation-cancel-btn')).toHaveTextContent('Cancel');
    expect(screen.getByTestId('form-confirmation-confirm-btn')).toHaveTextContent('Confirm');
  });

  it('renders the edit-settings modal content by default', () => {
    render(<FormConfirmationModal show onHide={jest.fn()} comparisonElement={comparisonElement} />);

    expect(screen.getByTestId('form-confirmation-title')).toHaveTextContent('Confirm changes');
  });

  it('calls the handlers when the buttons are clicked', () => {
    const onHide = jest.fn();
    const onConfirm = jest.fn();

    render(<FormConfirmationModal show onHide={onHide} onConfirm={onConfirm} comparisonElement={comparisonElement} />);

    fireEvent.click(screen.getByTestId('form-confirmation-cancel-btn'));
    fireEvent.click(screen.getByTestId('form-confirmation-confirm-btn'));

    expect(onHide).toHaveBeenCalledTimes(1);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('does not render when hidden', () => {
    render(<FormConfirmationModal show={false} onHide={jest.fn()} comparisonElement={comparisonElement} />);

    expect(screen.queryByTestId('form-confirmation-modal')).not.toBeInTheDocument();
  });
});
