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
import hashlib
from django.contrib.auth.decorators import login_required
from statistics_app.models import User
from api_tokens.forms import UserWbAPITokenEditForm
from statistics_app.models import Statics

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('api_tokens.views')

url_for_art_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST

def check_subscription_required(view_func):
    """Декоратор для проверки активной подписки"""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        
        # Получаем пользователя через proxy-модель
        try:
            user = User.objects.get(id=request.user.id)
        except User.DoesNotExist:
            messages.error(request, 'Пользователь не найден.')
            return redirect('accounts:login')
        
        # Проверяем наличие активной подписки
        if not (user.has_active_subscription() or 
                user.subscription_plan not in ['free', 'expired']):
            messages.error(request, 'Для доступа к управлению API токенами требуется активная подписка.')
            return redirect('payments:subscription_plans')
        
        return view_func(request, *args, **kwargs)
    return wrapper

@login_required
@check_subscription_required
def api_token_wb_register(request):
    # Получаем пользователя через proxy-модель
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден.')
        return redirect('accounts:login')
    
    # Считаем только активные токены
    active_tokens_count = UserWBToken.objects.get_active_tokens(user=user).count()
    
    if active_tokens_count >= 5:
        messages.error(request, 'Максимальное количество токенов для одного пользователя - 5. Удалите один из существующих токенов перед добавлением нового.')
        return render(request, 'api_tokens/api_token_register.html', {
            'form': UserWbAPITokenForm(),
            'max_tokens_reached': True
        })
    
    if request.method == 'POST':
        form = UserWbAPITokenForm(request.POST)
        form.user = user
        if form.is_valid():
            if not check_redis_connection():
                logger.error("Нет подключения к Redis")
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': 'Временная ошибка сервиса. Попробуйте позже.'
                })
            
            api_token_wb = form.cleaned_data.get('api_token_wb')
            token_name = form.cleaned_data.get('token_name') or 'Основной токен'

            # Проверяем существование активного токена с таким же значением
            existing_active_token = UserWBToken.objects.filter(
                user=user,
                deleted_at__isnull=True
            )
            
            # Проверяем по хэшу, есть ли уже такой активный токен
            token_hash = hashlib.sha256(api_token_wb.encode()).hexdigest()
            if existing_active_token.filter(token_hash=token_hash).exists():
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': 'Токен с таким значением уже существует среди ваших активных токенов.'
                })

            # Проверяем, есть ли удаленный токен с таким же значением для восстановления
            deleted_token = UserWBToken.objects.filter(
                user=user,
                token_hash=token_hash,
                deleted_at__isnull=False
            ).first()

            if deleted_token:
                # Проверяем, не истекла ли неделя
                if deleted_token.is_expired():
                    # Удаляем полностью старый токен
                    deleted_token.delete(soft_delete=False)
                    token_to_update = None
                else:
                    # Восстанавливаем токен
                    token_to_update = deleted_token
            else:
                token_to_update = None

            # Проверяем уникальность имени токена среди активных токенов
            if UserWBToken.objects.filter(
                user=user, 
                token_name=token_name,
                deleted_at__isnull=True
            ).exists():
                return render(request, 'api_tokens/api_token_register.html', {
                    'form': form,
                    'error': f'Токен с названием "{token_name}" уже существует. Выберите другое название.'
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

                # Создаем или обновляем токен
                if token_to_update:
                    # Обновляем существующий токен (можем изменить имя)
                    token_to_update.token_name = token_name
                    token_to_update.wb_api_token = api_token_wb
                    token_to_update.articul_numbers = results
                    token_to_update.is_active = True
                    token_to_update.deleted_at = None
                    token_to_update.save()
                    new_token = token_to_update
                    logger.info(f"Токен восстановлен с новым названием: {token_name}")
                else:
                    # Создаем новый токен
                    new_token = UserWBToken.objects.create(
                        user=user,
                        wb_api_token=api_token_wb,
                        token_name=token_name,
                        articul_numbers=results
                    )
                    logger.info(f"Создан новый токен {token_name}")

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
                
                return redirect('api_tokens:token_success')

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


@login_required
@check_subscription_required
def token_success_view(request):
    if not request.user.is_authenticated:
        return redirect('accounts:login')
    
    return render(request, 'api_tokens/token_success.html')


@login_required
@check_subscription_required
def delete_token(request, token_id):
    """Мягкое удаление токена"""
    # Получаем пользователя через proxy-модель
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден.')
        return redirect('accounts:login')
    
    token = get_object_or_404(UserWBToken, id=token_id, user=user)
    
    if request.method == 'POST':
        token_name = token.token_name
        token.delete(soft_delete=True)  # Мягкое удаление
        messages.success(request, f'Токен "{token_name}" успешно удален. Вы можете восстановить его в течение недели, добавив токен с тем же значением.')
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
    
@login_required
@check_subscription_required
def update_token(request, token_id):
    """Обновление существующего токена с сохранением существующей статистики"""
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден.')
        return redirect('accounts:login')
    
    token = get_object_or_404(UserWBToken, id=token_id, user=user)
    
    if request.method == 'POST':
        form = UserWbAPITokenEditForm(request.POST, token_instance=token)
        
        if form.is_valid():
            api_token_wb = form.cleaned_data.get('api_token_wb')
            
            # Простая проверка формата токена (минимальная валидация)
            if not api_token_wb or len(api_token_wb.strip()) < 10:
                messages.error(request, 'Токен слишком короткий. Проверьте правильность ввода.')
                return render(request, 'api_tokens/update_token.html', {
                    'form': form,
                    'token': token
                })
            
            try:

                # Обновляем только значение токена
                token.wb_api_token = api_token_wb
                token.save()
                
                logger.info(f"Токен {token.token_name} обновлен. Статистические данные сохранены.")
                
                messages.success(request, f'Токен "{token.token_name}" успешно обновлен! Все статистические данные сохранены и привязаны к новому токену.')
                return redirect('api_tokens:api_token_register')
                
            except Exception as e:
                logger.error(f"Ошибка при обновлении токена {token.id}: {e}")
                messages.error(request, f'Произошла ошибка при обновлении токена: {e}')
    
    else:
        form = UserWbAPITokenEditForm(token_instance=token)
    
    return render(request, 'api_tokens/update_token.html', {
        'form': form,
        'token': token
    })