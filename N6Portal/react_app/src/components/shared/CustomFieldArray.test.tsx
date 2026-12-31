import React, { PropsWithChildren } from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import { useForm } from 'react-hook-form';
import userEvent from '@testing-library/user-event';
import CustomFieldArray, { IProps } from 'components/shared/CustomFieldArray';
import { TEditSettingsForm } from 'components/pages/editSettings/EditSettingsForm';
import { validateDomainNotRequired } from 'components/forms/validation/validationSchema';
import { validateEmailNotRequired } from 'components/forms/validation/validationSchema';
import { FormProviderTestWrapper, LanguageProviderTestWrapper } from 'utils/testWrappers';

// Mock the SVG imports
jest.mock('images/delete.svg', () => ({
  ReactComponent: () => <div data-testid="trash-icon" />
}));
jest.mock('images/plus.svg', () => ({
  ReactComponent: () => <div data-testid="plus-icon" />
}));
jest.mock('images/restore.svg', () => ({
  ReactComponent: () => <div data-testid="restore-icon" />
}));

interface WrapperProps extends PropsWithChildren {
  defaultFormValues?: Partial<TEditSettingsForm>;
  componentProps: IProps;
}

const Wrapper: React.FC<WrapperProps> = ({ children, defaultFormValues = {}, componentProps }) => {
  // If updatedValues exists, use only those values, otherwise use defaultValues
  const mergedValues = componentProps.updatedValues || componentProps.defaultValues;

  const initialValues = {
    [componentProps.name]: mergedValues,
    ...defaultFormValues
  };

  const methods = useForm<TEditSettingsForm>({
    mode: 'onBlur',
    defaultValues: initialValues
  });

  return (
    <LanguageProviderTestWrapper locale="en">
      <FormProviderTestWrapper formMethods={methods}>{children}</FormProviderTestWrapper>
    </LanguageProviderTestWrapper>
  );
};

const defaultProps: IProps = {
  name: 'fqdns',
  label: 'FQDN',
  entryFieldPlaceholder: 'Add FQDN',
  defaultValues: [{ value: 'domain1.com' }, { value: 'domain2.com' }],
  validate: validateDomainNotRequired,
  header: 'FQDNs',
  updatedValues: undefined
};

const DUPLICATE_VALUE_MESSAGE = 'This value is already listed or has been removed.';

const renderWithWrapper = (props: IProps = defaultProps) => {
  return render(
    <Wrapper componentProps={props}>
      <CustomFieldArray {...props} />
    </Wrapper>
  );
};

const getEntryFieldElements = () => {
  const entryField = screen.getByTestId('fqdns-entry-field');
  return {
    entryField,
    input: within(entryField).getByRole('textbox'),
    addButton: within(entryField).getByLabelText('fqdns-add-button')
  };
};

const typeAndAddDomain = async (domain: string) => {
  const { input, addButton } = getEntryFieldElements();
  await userEvent.type(input, domain);
  await userEvent.click(addButton);
};

describe('CustomFieldArray', () => {
  describe('Rendering', () => {
    it('renders header and tooltip correctly', () => {
      const tooltipText = 'Test tooltip';
      const propsWithTooltip = { ...defaultProps, tooltip: <div>{tooltipText}</div> };
      renderWithWrapper(propsWithTooltip);

      expect(screen.getByText('FQDNs')).toBeInTheDocument();
      expect(screen.getByText(tooltipText)).toBeInTheDocument();
    });

    it('renders initial fields with correct attributes', () => {
      renderWithWrapper();
      const fields = screen.getAllByTestId(/fqdns-field-/i);

      fields.forEach((field, index) => {
        const input = within(field).getByRole('textbox');
        const deleteButton = within(field).getByLabelText(`fqdns-remove-button-${index}`);
        expect(within(field).getByTestId('trash-icon')).toBeInTheDocument();

        expect(input).toBeDisabled();
        expect(deleteButton).toBeEnabled();
        expect(within(field).getByLabelText('FQDN')).toBeInTheDocument();
        expect(field).toHaveClass('custom-field-array-enable');
      });
    });

    it('renders entry field with correct attributes', () => {
      renderWithWrapper();
      const entryField = screen.getByTestId('fqdns-entry-field');

      const input = within(entryField).getByRole('textbox');
      const addButton = within(entryField).getByLabelText('fqdns-add-button');

      expect(input).toHaveValue('');
      expect(input).toBeEnabled();
      expect(addButton).toBeEnabled();
    });
  });

  describe('Field Addition', () => {
    it('adds new field with valid domain and clears entry field', async () => {
      renderWithWrapper();

      await typeAndAddDomain('newdomain.com');

      const fields = await waitFor(() => {
        const fields = screen.getAllByTestId(/fqdns-field-/i);
        expect(fields).toHaveLength(3);
        return fields;
      });

      await waitFor(() => {
        const newField = within(fields[2]).getByRole('textbox');
        expect(newField).toHaveValue('newdomain.com');
      });

      expect(getEntryFieldElements().input).toHaveValue('');
    });

    it('trims surrounding whitespace before adding an entry', async () => {
      renderWithWrapper();

      await typeAndAddDomain(' newdomain.com ');

      await waitFor(() => {
        const fields = screen.getAllByTestId(/fqdns-field-/i);
        expect(fields).toHaveLength(3);
        expect(within(fields[2]).getByRole('textbox')).toHaveValue('newdomain.com');
      });
    });

    it('validates on blur without committing the entry', async () => {
      renderWithWrapper();

      const { input } = getEntryFieldElements();
      await userEvent.type(input, 'newdomain.com');
      await userEvent.tab();

      await waitFor(() => expect(input).toHaveValue('newdomain.com'));
      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(2);
      expect(input).toBeEnabled();
    });

    it('does not add a whitespace-only entry', async () => {
      renderWithWrapper();

      await typeAndAddDomain('   ');

      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(2);
    });

    it('validates domain format before adding', async () => {
      renderWithWrapper();

      await typeAndAddDomain('invalid-domain.');

      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(2);
    });

    it('rejects an exact duplicate by default', async () => {
      renderWithWrapper();

      await typeAndAddDomain('domain1.com');

      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(2);
      expect(getEntryFieldElements().input).toHaveValue('domain1.com');
      expect(await screen.findByText(DUPLICATE_VALUE_MESSAGE)).toBeInTheDocument();
    });

    it('allows a case-only difference when duplicate comparison is case-sensitive', async () => {
      renderWithWrapper({
        ...defaultProps,
        validate: {},
        duplicateCaseSensitive: true
      });

      await typeAndAddDomain('DOMAIN1.COM');

      await waitFor(() => {
        expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(3);
      });

      const fields = screen.getAllByTestId(/fqdns-field-/i);
      expect(within(fields[2]).getByRole('textbox')).toHaveValue('DOMAIN1.COM');
      expect(screen.queryByText(DUPLICATE_VALUE_MESSAGE)).not.toBeInTheDocument();
    });

    it('rejects a case-only difference when duplicate comparison is case-insensitive', async () => {
      renderWithWrapper({ ...defaultProps, duplicateCaseSensitive: false });

      await typeAndAddDomain('DOMAIN1.COM');

      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(2);
      expect(getEntryFieldElements().input).toHaveValue('DOMAIN1.COM');
      expect(await screen.findByText(DUPLICATE_VALUE_MESSAGE)).toBeInTheDocument();
    });
  });

  describe('Field Removal and Restoration', () => {
    it('removes field and shows it in restore section with correct attributes', async () => {
      renderWithWrapper();

      await userEvent.click(screen.getByLabelText('fqdns-remove-button-0'));

      const { restoreField, restoreInput, restoreButton } = await waitFor(() => {
        const restoreFields = screen.getAllByTestId(/fqdns-restore-field-/i);
        const matchingField = restoreFields.find(
          (field) => within(field).queryByRole('textbox')?.getAttribute('value') === 'domain1.com'
        );

        expect(matchingField).toBeDefined();

        const index = matchingField!.getAttribute('data-testid')!.split('-').at(-1);
        return {
          restoreField: matchingField!,
          restoreInput: within(matchingField!).getByRole('textbox'),
          restoreButton: within(matchingField!).getByLabelText(`fqdns-restore-button-${index}`)
        };
      });

      expect(restoreInput).toHaveValue('domain1.com');
      expect(restoreInput).toBeDisabled();
      expect(restoreButton).toBeEnabled();
      expect(within(restoreField).getByTestId('restore-icon')).toBeInTheDocument();
    });

    it('rejects re-entering a removed baseline value and leaves it available to restore', async () => {
      renderWithWrapper();

      await userEvent.click(screen.getByLabelText('fqdns-remove-button-0'));
      await screen.findByTestId('fqdns-restore-field-0');

      await typeAndAddDomain('domain1.com');

      expect(screen.getAllByTestId(/fqdns-field-/i)).toHaveLength(1);
      expect(screen.getByTestId('fqdns-restore-field-0')).toBeInTheDocument();
      expect(getEntryFieldElements().input).toHaveValue('domain1.com');
      expect(await screen.findByText(DUPLICATE_VALUE_MESSAGE)).toBeInTheDocument();
    });
  });

  describe('Updated Values Handling - pending changes', () => {
    it('handles updated values IUpdateInfo correctly showing removed fields in restore section', () => {
      const propsWithUpdatedValues = {
        ...defaultProps,
        updatedValues: [{ value: 'domain1.com' }],
        disabled: true
      };

      renderWithWrapper(propsWithUpdatedValues);

      // Check active fields
      const fields = screen.getAllByTestId(/fqdns-field-/i);
      expect(fields).toHaveLength(1);

      fields.forEach((field, index) => {
        const input = within(field).getByRole('textbox');
        const deleteButton = within(field).getByLabelText(`fqdns-remove-button-${index}`);

        expect(input).toBeDisabled();
        expect(deleteButton).toBeDisabled();
      });

      // Check restore fields
      const restoreField = screen.getByTestId('fqdns-restore-field-0');
      expect(within(restoreField).getByRole('textbox')).toHaveValue('domain2.com');
      expect(within(restoreField).getByLabelText('fqdns-restore-button-0')).toBeDisabled();
    });
  });

  describe('Disabled State', () => {
    it('hides the entry field and disables existing field actions when disabled', () => {
      renderWithWrapper({ ...defaultProps, disabled: true });

      expect(screen.queryByTestId('fqdns-entry-field')).not.toBeInTheDocument();

      const fields = screen.getAllByTestId(/fqdns-field-/i);
      fields.forEach((field, index) => {
        expect(within(field).getByRole('textbox')).toBeDisabled();
        expect(within(field).getByLabelText(`fqdns-remove-button-${index}`)).toBeDisabled();
      });
    });
  });

  describe('Restore Section', () => {
    it('restores the displayed value regardless of removal order', async () => {
      renderWithWrapper();

      await userEvent.click(screen.getByLabelText('fqdns-remove-button-1'));
      await screen.findByTestId('fqdns-restore-field-0');
      await userEvent.click(screen.getByLabelText('fqdns-remove-button-0'));
      await waitFor(() => expect(screen.getAllByTestId(/fqdns-restore-field-/i)).toHaveLength(2));

      const restoreField = screen
        .getAllByTestId(/fqdns-restore-field-/i)
        .find((field) => (within(field).getByRole('textbox') as HTMLInputElement).value === 'domain1.com')!;
      const index = restoreField.getAttribute('data-testid')!.split('-').at(-1);

      await userEvent.click(within(restoreField).getByLabelText(`fqdns-restore-button-${index}`));

      await waitFor(() => {
        const fields = screen.getAllByTestId(/fqdns-field-/i);
        expect(fields).toHaveLength(1);
        expect(within(fields[0]).getByRole('textbox')).toHaveValue('domain1.com');
      });

      const remainingRestoreFields = screen.getAllByTestId(/fqdns-restore-field-/i);
      expect(remainingRestoreFields).toHaveLength(1);
      expect(within(remainingRestoreFields[0]).getByRole('textbox')).toHaveValue('domain2.com');
    });
  });
});

describe('CustomFieldArray – restore ordering regression', () => {
  const emailProps: IProps = {
    name: 'notification_emails',
    label: 'Notification email',
    entryFieldPlaceholder: 'Add notificationemail',
    header: 'Notification emails',
    defaultValues: [{ value: 'test2@test.com' }, { value: 'test3@test.com' }, { value: 'test@test.com' }],
    validate: validateEmailNotRequired,
    duplicateCaseSensitive: false,
    updatedValues: undefined
  };

  const getCommittedValues = () =>
    screen
      .queryAllByTestId(/^notification_emails-field-\d+$/)
      .map((field) => (within(field).getByRole('textbox') as HTMLInputElement).value);

  const getRestoreFields = () => screen.queryAllByTestId(/^notification_emails-restore-field-\d+$/);

  const clickRestore = async () => {
    const [restoreField] = getRestoreFields();
    const index = restoreField.getAttribute('data-testid')!.split('-').at(-1);
    await userEvent.click(within(restoreField).getByLabelText(`notification_emails-restore-button-${index}`));
  };

  it('renders the original order (screenshot 1)', () => {
    renderWithWrapper(emailProps);

    expect(getCommittedValues()).toEqual(['test2@test.com', 'test3@test.com', 'test@test.com']);
    expect(getRestoreFields()).toHaveLength(0);
  });

  it('moves the removed middle row into the restore section (screenshot 2)', async () => {
    renderWithWrapper(emailProps);

    await userEvent.click(screen.getByLabelText('notification_emails-remove-button-1'));

    await waitFor(() => expect(getCommittedValues()).toEqual(['test2@test.com', 'test@test.com']));
    const restoreFields = getRestoreFields();
    expect(restoreFields).toHaveLength(1);
    expect(within(restoreFields[0]).getByRole('textbox')).toHaveValue('test3@test.com');
  });

  it('restores the removed value at its original position (screenshot 3)', async () => {
    renderWithWrapper(emailProps);

    await userEvent.click(screen.getByLabelText('notification_emails-remove-button-1'));
    await waitFor(() => expect(getRestoreFields()).toHaveLength(1));

    await clickRestore();

    await waitFor(() => expect(getRestoreFields()).toHaveLength(0));
    expect(getCommittedValues()).toEqual(['test2@test.com', 'test3@test.com', 'test@test.com']);
  });

  it('never duplicates a value when restore is clicked repeatedly (screenshot 4)', async () => {
    renderWithWrapper(emailProps);

    await userEvent.click(screen.getByLabelText('notification_emails-remove-button-1'));
    await waitFor(() => expect(getRestoreFields()).toHaveLength(1));

    await clickRestore();
    // Under the bug the restore row survives; click it again exactly as in the screenshots.
    if (getRestoreFields().length > 0) {
      await clickRestore();
    }

    await waitFor(() => {
      const values = getCommittedValues();
      expect(values).toHaveLength(3);
      expect(new Set(values.map((value) => value.toLowerCase())).size).toBe(values.length);
    });
    expect(getCommittedValues()).toEqual(['test2@test.com', 'test3@test.com', 'test@test.com']);
    expect(getRestoreFields()).toHaveLength(0);
  });
});
