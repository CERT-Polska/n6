import { FC } from 'react';
import { Modal } from 'react-bootstrap';
import { useTypedIntl } from 'utils/useTypedIntl';
import CustomButton from 'components/shared/CustomButton';

interface IProps {
  show: boolean;
  onHide: () => void;
  onConfirm?: () => void;
  comparisonElement: React.ReactNode;
  mode?: 'signup' | 'edit-settings';
}

const FormConfirmationModal: FC<IProps> = ({ show, onHide, onConfirm, comparisonElement, mode }) => {
  const { messages } = useTypedIntl();

  return (
    <Modal
      data-testid="form-confirmation-modal"
      show={show}
      className="form-confirmation-modal"
      onHide={onHide}
      centered
    >
      <Modal.Header>
        <Modal.Title data-testid="form-confirmation-title">
          {mode === 'signup' ? messages.signup_modal_title : messages.edit_settings_api_key_confirmation_title}
        </Modal.Title>
      </Modal.Header>
      <Modal.Body>{comparisonElement}</Modal.Body>
      <Modal.Footer>
        <CustomButton
          dataTestId="form-confirmation-cancel-btn"
          variant="link"
          text={`${messages.edit_settings_api_key_confirmation_cancel_btn}`}
          onClick={onHide}
        />
        <CustomButton
          dataTestId="form-confirmation-confirm-btn"
          variant="primary"
          text={`${messages.edit_settings_api_key_confirmation_confirm_btn}`}
          onClick={onConfirm}
        />
      </Modal.Footer>
    </Modal>
  );
};

export default FormConfirmationModal;
