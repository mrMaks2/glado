from django import forms
from datetime import timedelta

class StatisticsForm(forms.Form):

    article = forms.CharField(
        label='Артикул товара',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )

    date_start = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker3',
            'placeholder': 'Введите дату начала фильтрации (Формат YYYY-MM-DD)'
        })
    )
    date_end = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker4',
            'placeholder': 'Введите дату конца фильтрации (Формат YYYY-MM-DD)'
        })
    )

    date_start_2 = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker5',
            'placeholder': 'Введите дату начала фильтрации (Формат YYYY-MM-DD)'
        })
    )

    date_end_2 = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker6',
            'placeholder': 'Дата окончания будет рассчитана автоматически'
        })
    )

    def clean(self):
        cleaned_data = super().clean()
        date_start = cleaned_data.get('date_start')
        date_end = cleaned_data.get('date_end')
        date_start_2 = cleaned_data.get('date_start_2')
        date_end_2 = cleaned_data.get('date_end_2')  # ИСПРАВЛЕНИЕ: получаем значение

        # Автоматически устанавливаем date_end_2, если заполнены date_start, date_end и date_start_2
        if date_start and date_end and date_start_2 and not date_end_2:
            # Вычисляем разницу в днях между date_start и date_end
            delta_days = (date_end - date_start).days
            
            # Устанавливаем date_end_2 как date_start_2 + delta_days дней
            cleaned_data['date_end_2'] = date_start_2 + timedelta(days=delta_days)  # ИСПРАВЛЕНИЕ: сохраняем в cleaned_data

        return cleaned_data
    

class RabochkaForm(forms.Form):

    article = forms.CharField(
        label='Артикул товара',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )

    date_start = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker6',
            'placeholder': 'Введите дату начала фильтрации (Формат YYYY-MM-DD)'
        })
    )
    date_end = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker7',
            'placeholder': 'Введите дату конца фильтрации (Формат YYYY-MM-DD)'
        })
    )

class CommentsForm(forms.Form):
    def __init__(self, *args, **kwargs):
        dates = kwargs.pop('dates', [])
        article_number = kwargs.pop('article_number', '')
        super().__init__(*args, **kwargs)
        
        # Динамически создаем поля для каждой даты
        for date in dates:
            self.fields[f'comment_{date}'] = forms.CharField(
                required=False,
                widget=forms.Textarea(attrs={
                    'class': 'form-control form-control-sm',
                    'placeholder': 'Комментарий...',
                    'rows': 2,
                    'data-date': date,
                    'data-article': article_number
                })
            )