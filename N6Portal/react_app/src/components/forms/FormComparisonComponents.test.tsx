import { render, screen } from '@testing-library/react';
import { ElementsComparisonArrow, ElementsComparisonDifferences } from './FormComparisonComponents';

jest.mock('images/right_arrow.svg', () => ({
  ReactComponent: () => <span data-testid="right-arrow" />
}));

describe('FormComparisonComponents', () => {
  describe('ElementsComparisonArrow', () => {
    it('renders the label, source value, target value, and arrow', () => {
      render(
        <ElementsComparisonArrow label="Language" from="English" to="Polish" parseItem={(item) => item ?? 'None'} />
      );

      expect(screen.getByText('Language:')).toBeInTheDocument();
      expect(screen.getByText('English')).toBeInTheDocument();
      expect(screen.getByText('Polish')).toBeInTheDocument();
      expect(screen.getByTestId('right-arrow')).toBeInTheDocument();
    });

    it('uses the provided parser for values', () => {
      render(
        <ElementsComparisonArrow
          label="Enabled"
          from="true"
          to="false"
          parseItem={(item) => (item === 'true' ? 'Yes' : 'No')}
        />
      );

      expect(screen.getByText('Yes')).toBeInTheDocument();
      expect(screen.getByText('No')).toBeInTheDocument();
    });
  });

  describe('ElementsComparisonDifferences', () => {
    it('renders added and removed values', () => {
      render(<ElementsComparisonDifferences label="ASNs" added={['123', '456']} removed={['789']} />);

      expect(screen.getByText('ASNs:')).toBeInTheDocument();
      expect(screen.getByText('123')).toBeInTheDocument();
      expect(screen.getByText('456')).toBeInTheDocument();
      expect(screen.getByText('789')).toBeInTheDocument();

      expect(document.querySelector('.form-comparison-added')).toBeInTheDocument();
      expect(document.querySelector('.form-comparison-removed')).toBeInTheDocument();
    });

    it('does not render empty differences', () => {
      render(<ElementsComparisonDifferences label="ASNs" added={null} removed={[]} />);

      expect(screen.getByText('ASNs:')).toBeInTheDocument();
      expect(document.querySelector('.form-comparison-added')).not.toBeInTheDocument();
      expect(document.querySelector('.form-comparison-removed')).not.toBeInTheDocument();
    });
  });
});
