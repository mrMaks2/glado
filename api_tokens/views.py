from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from api_tokens.forms import UserWbAPITokenForm
from api_tokens.models import UserWBToken
import requests
import logging
from statistics_app.tasks import process_all_users_advertising_stats
import redis
from django.conf import settings
import time
from django.core.exceptions import ValidationError

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('api_tokens.views')

url_for_art_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST

# Create your views here.
def api_token_wb_register(request):

    # Проверка аутентификации пользователя
    if not request.user.is_authenticated:
        return redirect('accounts:login')  # Перенаправление на страницу входа
    
    user_tokens_count = UserWBToken.objects.filter(user=request.user).count()
    if user_tokens_count >= 5:
        messages.error(request, 'Максимальное количество токенов для одного пользователя - 5. Удалите один из существующих токенов перед добавлением нового.')
        return render(request, 'api_tokens/api_token_register.html', {
            'form': UserWbAPITokenForm(),
            'max_tokens_reached': True  # Флаг для шаблона
        })
    
    if request.method == 'POST':
        form = UserWbAPITokenForm(request.POST)
        form.user = request.user
        if form.is_valid():

            if not check_redis_connection():
                logger.error("Нет подключения к Redis")
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': 'Временная ошибка сервиса. Попробуйте позже.'
                })
            
            api_token_wb = form.cleaned_data.get('api_token_wb')
            token_name = form.cleaned_data.get('token_name') or 'Основной токен'

            if UserWBToken.objects.filter(user=request.user, token_name=token_name).exists():
                return render(request, 'api_tokens/api_token_register.html', {
                        'form': form,
                        'error': f'Токен с названием {token_name} уже существует.'
                    })

            headers = {
                'Authorization': api_token_wb
            }

            results = []

            params = {
                "settings": {
                    "cursor": {
                        "limit": 100
                    },
                    "filter": {
                        "withPhoto": -1
                    }
                }
            }

            try:
                response = requests.post(url_for_art_list, headers=headers, json=params)
                if response.status_code != 200:
                    return render(request, 'api_tokens/api_token_register.html', {
                        'form': form,
                        'error': f'Ошибка №{response.status_code} при получении данных. Проверьте правильность токена.'
                    })
                
                response_json = response.json()
                updatedAt = response_json.get('cursor', {}).get('updatedAt', '')
                nmID = response_json.get('cursor', {}).get('nmID', 0)
                total = response_json.get('cursor', {}).get('total', 0)

                for resp in response_json.get('cards', []):
                    results.append(resp.get('nmID', 0))

                while total > 99:
                    params = {
                        "settings": {
                            "cursor": {
                                "limit": 100,
                                "updatedAt": updatedAt,
                                "nmID": nmID
                            },
                            "filter": {
                                "withPhoto": -1
                            }
                        }
                    }

                    response = requests.post(url_for_art_list, headers=headers, json=params)
                    if response.status_code != 200:
                        return render(request, 'api_tokens/api_token_register.html', {
                            'form': form,
                            'error': f'Ошибка №{response.status_code} при получении дополнительных данных'
                        })
                    
                    response_json = response.json()
                    updatedAt = response_json.get('cursor', {}).get('updatedAt', '')
                    nmID = response_json.get('cursor', {}).get('nmID', 0)
                    total = response_json.get('cursor', {}).get('total', 0)

                    for resp in response_json.get('cards', []):
                        results.append(resp.get('nmID', 0))

                # Создаем или обновляем токен пользователя
                new_token = UserWBToken.objects.create(
                    user=request.user,
                    wb_api_token=api_token_wb,
                    token_name=token_name,
                    articul_numbers=results
                )

                time.sleep(2)
                
                try:
                    process_all_users_advertising_stats.delay(interval=30, token_id=new_token.id)
                    logger.info(f"Задача успешно отправлена в Celery для токена {new_token.id}")
                except Exception as e:
                    logger.error(f"Ошибка при отправке задачи в Celery: {e}")
                    return render(request, 'api_tokens/api_token_register.html', {
                        'form': form,
                        'error': f'Ошибка при запуске обработки данных: {e}'
                    })
                
                return redirect('api_tokens:token_success')  # Перенаправление на страницу успеха

            except requests.RequestException as e:
                logger.error(f"Ошибка при запросе к WB API: {e}")
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': f'Ошибка соединения с WB API: {e}'
                })
            
            except ValidationError as e:
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': e.message
                })
                
            except Exception as e:
                logger.error(f"Неожиданная ошибка: {e}")
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': f'Произошла непредвиденная ошибка: {e}'
                })
            
    form = UserWbAPITokenForm()
    return render(request, 'api_tokens/api_token_register.html', {'form': form})

def token_success_view(request):
    if not request.user.is_authenticated:
        return redirect('accounts:login')
    
    return render(request, 'api_tokens/token_success.html')

def delete_token(request, token_id):
    """Удаление токена"""
    if not request.user.is_authenticated:
        return redirect('accounts:login')
    
    token = get_object_or_404(UserWBToken, id=token_id, user=request.user)
    
    if request.method == 'POST':
        token_name = token.token_name
        token.delete()
        messages.success(request, f'Токен "{token_name}" успешно удален.')
        return redirect('api_tokens:api_token_register')
    
    return render(request, 'api_tokens/confirm_delete.html', {'token': token})

def check_redis_connection():
    """Проверка подключения к Redis"""
    try:
        r = redis.Redis(**settings.REDIS_CONNECTION_CONFIG)
        r.ping()
        return True
    except redis.ConnectionError:
        return False